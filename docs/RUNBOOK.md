# goldbot runbook (owner's guide)

**Start with the one-page [owner guide](OWNER_GUIDE.md) (setup checklist, daily use, decisions); this runbook has the detail.**

This is the step-by-step guide for running goldbot on the Windows VPS. It is written for the owner, not for a
developer. Every command, service name, file and setting below exists in this repository; where a step depends
on something outside the repository (Windows, Cloudflare, Telegram, Node.js) the guide says so.

Conventions used below:

* All commands are typed in **PowerShell on the VPS**, in the folder `C:\goldbot` (the bootstrap script puts the
  repository there). Start every session with `cd C:\goldbot`.
* goldbot's Python lives in `C:\goldbot\.venv`, so commands are written as `.\.venv\Scripts\python -m ...`.
* Anything in angle brackets, such as `<tunnel token>`, is a placeholder for your own value. Never paste a real
  password, token or key into a chat, an issue or a file in the repository. goldbot asks for secrets itself and
  keeps them in Windows Credential Manager (the "keyring").
* All times are **UTC**.
* "State folder" means `C:\goldbot\state`. "Logs folder" means `C:\goldbot\logs`.

## 0. Free hosting on Oracle Cloud, from a Mac (recommended)

goldbot can run with **no Windows machine and no monthly cost** on two Oracle Cloud "Always Free" virtual machines.
Everything below is done from your Mac: the Oracle website in a browser, and the **Terminal** app for SSH. Sections
1-2 (a Windows VPS) remain the alternative.

| VM | Oracle shape (Always Free) | What runs there |
| --- | --- | --- |
| **brain** | VM.Standard.A1.Flex (ARM), 2 OCPU, 12 GB (the Always Free total since mid-2026), Ubuntu 24.04 | engine, supervisor, scheduler (retraining), dashboard API, Telegram, news |
| **mt5** | VM.Standard.E2.1.Micro (x86), 1 GB, Ubuntu 24.04 | MT5 terminal under Wine + the goldbot bridge |

The engine reaches the terminal through the bridge (`goldbot/execution/bridge.py`) on Oracle's private network.
MT5 under Wine is less proven than MT5 on Windows: it is used for the demo phase; before real money the demo
record decides whether it is reliable enough.

### 0.1 Oracle account (browser)
1. Sign up at oracle.com/cloud/free (a card is needed for verification). Pick a **home region** close to London
   (IC Markets' MT5 servers are in London/NY4); the region cannot be changed later.
2. Upgrade the account to **Pay As You Go** (Billing -> Upgrade). Always Free resources stay free; without the
   upgrade Oracle may reclaim VMs it considers idle. Set a budget alert of $1 (Billing -> Budgets) so any charge
   would tell you at once.
3. On your Mac, make an SSH key once: open Terminal and run `ssh-keygen -t ed25519` (press Enter at each question).

### 0.2 Create the two VMs (browser)
Compute -> Instances -> Create, both in the same VCN (the wizard's default network):
1. **brain**: image Ubuntu 24.04, shape *Ampere* VM.Standard.A1.Flex with 2 OCPU / 12 GB (Oracle halved the free A1 total in 2026; more than that is billed or may be terminated), paste the contents of
   `~/.ssh/id_ed25519.pub` (`cat ~/.ssh/id_ed25519.pub` in Terminal). If it says *out of capacity*, try another
   availability domain or retry later; this is common for free ARM VMs.
2. **mt5**: image Ubuntu 24.04, shape *AMD* VM.Standard.E2.1.Micro, same SSH key.
3. Note each VM's **public IP** and the brain's **private IP** (instance page -> Primary VNIC). Do not put these in
   the repository, an issue or a chat.
4. No firewall changes: the brain reaches the bridge through an SSH tunnel (port 22, open by default inside the
   VCN) and the dashboard goes out through Cloudflare Tunnel. The bridge itself listens only on the MT5 box's
   127.0.0.1.

### 0.3 The MT5 box
Root runs the bootstrap, so it runs only a copy whose hash you checked on your Mac, at a commit on `main`
(`<SHA>`, `<HASH>`: docs/deploy/first-deploy.md P6 shows how to get both). Run it inside `tmux new -s boot`; it
ignores a dropped connection and logs to `/root/goldbot-bootstrap.log`.
```bash
ssh ubuntu@<mt5 public ip>
curl -fsSLo mt5_bootstrap.sh https://raw.githubusercontent.com/engraamirkhan/goldbot/<SHA>/goldbot/ops/linux/mt5_bootstrap.sh
echo "<HASH>  mt5_bootstrap.sh" | sha256sum -c - && sudo bash mt5_bootstrap.sh <SHA>
```
Log in to your IC Markets demo **once** (MT5 keeps the login; goldbot never sees the password):
1. On the VM: `sudo systemctl start goldbot-vnc`.
2. On your Mac, a second Terminal window: `ssh -L 5900:localhost:5900 ubuntu@<mt5 public ip>`.
3. In Finder: Go -> Connect to Server -> `vnc://localhost:5900` (macOS Screen Sharing; leave the password empty).
4. In that window the terminal should be open. If it is not, start it on the VM with
   `sudo systemctl start goldbot-mt5-terminal@icm-demo`. Its unit is the only thing that starts the terminal, and it
   refuses to start a second one. Never start it by hand with `wine`. The bootstrap installs MetaQuotes' generic terminal, which has **no IC Markets servers** (ADR 0020),
   so do not use File -> Login to Trade Account first. Instead: File -> Open an Account -> type `ICMarkets` in the
   search box -> pick **Raw Trading Ltd** (the company behind the ICMarketsSC servers) -> Next -> **Connect with an
   existing trade account** -> your login, password, server **ICMarketsSC-Demo**, tick **Save password** -> Finish.
   This downloads the server list into `Config/servers.dat`; later logins can use File -> Login as usual.
   Check `XAUUSD` is in Market Watch, and enable Tools -> Options -> Expert Advisors -> *Allow algorithmic trading*.
   Leave the terminal open. If you close it, its unit starts it again within 15 s.

   *Symptom when the server list is missing:* File -> Login with ICMarketsSC-Demo does nothing at all: no line in
   the Journal, no network connection, the corner keeps showing "No connection". Fix: the Open an Account flow above.
5. `sudo systemctl stop goldbot-vnc`, close the tunnel window.

**Later logins need no VNC** (owner directive 2026-10-20). With the password in the box's keyring
(`goldbot-mt5 accounts add icm-demo`, hidden prompts, once), the bridge logs the terminal in by itself when its
attach fails or `/health` finds no account, to the configured login only (`goldbot/ops/login.py`, settings
`mt5_login`). By hand: `goldbot-mt5 login icm-demo` prints `ok: icm-demo: logged in (demo, ICMarketsSC-Demo)` or
`failed: icm-demo: <reason>`, never the login or password. A refused password (`-6`) is marked in
`state/mt5-login/icm-demo.refused` (time and code only) and nothing sends it again, through any restart, until you
store it again with `goldbot-mt5 accounts set mt5-icm-demo` (that clears the mark), because the broker locks an
account after repeated bad passwords. If the password at the broker was reset and the stored one is right,
`goldbot-mt5 login icm-demo --retry-refused` tries exactly once. The package gives the same `-6` when the broker's auth service is down (weekend maintenance), so the login reads the terminal journal (`<terminal dir>/logs/<YYYYMMDD>.log`): a `failed (Service is not available)` / `(No connection)` reason is retried like a timeout and never marked. Before a `-6` latches, the login waits `JOURNAL_SETTLE_S` (1 s) and reads the journal once more (the line can land late; goldbot/ops/login.py); the bridge's SelfHeal holds the terminal lock through that wait, so a close queued behind it can wait up to 1 s longer (exits are never refused, only delayed). If a mark predates that fix, check the journal before clearing it (reason only, digits masked): `sudo cat <terminal dir>/logs/<day>.log | iconv -f UTF-16LE -t UTF-8 | grep -a 'authoriz' | sed -E 's/[0-9]{5,}/<N>/g'`; a broker-side reason followed by an `authorized on` line means the password is good: stop the watchdog timer and bridge, then `--retry-refused` once (incident 2026-11-01). `Invalid account` means it is not: stop, never retry. While a mark stands the bridge watchdog never restarts the terminal (journal: `login refusal mark stands ... not restarting`; a restart cannot clear it and makes the terminal try its saved login again), and the brain pages once: `FAIL terminal:<account>: MT5 login refused and latched` when the bridge serves /health, or `FAIL bridge:<account>: MT5 bridge unreachable for 5 min` when it is in a restart loop (a warning before 5 min; one page per outage, closed after 3 min answering; outage record `state/health_outages.db`, deleting it only restarts the clock). The watchdog is a root-owned copy: install this release's with `mt5-box-upgrade.sh` (RUNBOOK 0.5). Other failures wait 20 s, 40 s, ... up to 10 min
between logins, and at most 6 logins an hour are sent; both are kept in `state/mt5-login/`, so restarts reset
neither. The very first
login on a freshly built terminal (no `Config/servers.dat` yet) may still need the Open an Account flow above: try the
command first and use VNC only if it fails.

The bridge never starts the terminal. `goldbot-bridge@icm-demo` requires `goldbot-mt5-terminal@icm-demo`, so starting
the bridge starts the terminal first. The bridge then waits up to 60 s for the terminal process and attaches to it
through the MT5 Python API with
`initialize(path=r"C:\MT5\ICMarkets\terminal64.exe", timeout=60000)` (`terminal_path` in `config/accounts.yaml`,
`MT5_INIT_TIMEOUT_MS` in `goldbot/execution/mt5_adapter.py`). Without `path=` it fails with IPC timeout `-10005`.
If a hand test from the Windows Python on the box shows `-10005`, check the path is given and the terminal runs
under the same user (`mt5`) and `DISPLAY=:99`.

Bridge address and token:
```bash
goldbot-mt5 accounts bridge-serve icm-demo     # your MT5 login number, then 127.0.0.1:8765; prints a token ONCE
sudo systemctl start goldbot-bridge@icm-demo
```
Copy the token straight into `goldbot run setup` on the brain (step 2); do not save it anywhere else. Do this
step only when the brain is installed and you are about to run setup, so the token is never left in a window. The bridge refuses every call
until it has seen the terminal logged in to that login on the registered demo server as a **demo** account. Until then it only
answers `GET /health`, with the terminal's state (`not_logged_in`, `wrong_account`, ...). On the box,
`curl -s 127.0.0.1:8765/health` shows that state, and the brain shows it as `terminal:icm-demo` (see "Terminal down").

### 0.3b Adding an account box (one MT5 box per account; first one `icm-probe` on `goldbot-mt5-probe`)
Each further MT5 account gets its own E2.1.Micro box built exactly like 0.3 (docs/ops/icm-probe-account-plan.md,
Option B): its own Wine prefix, terminal at `C:\MT5\ICMarkets`, bridge on the box's own `127.0.0.1:8765`. Only the
unit instances carry the account. On the brain each box gets its own tunnel, `goldbot-bridge-tunnel@<account>`, on
its own local port (`icm-probe`: **8766**). `icm-demo` keeps `goldbot-bridge-tunnel.service` on 8765, unchanged.
Hosts are SSH aliases in `~/.ssh/goldbot.conf`; no address, login or token goes into the repo, a commit or a chat.
`<SHA>`/`<HASH>` as in 0.3. The `icm-probe` entry in `config/accounts.yaml` must be on `main` at `<SHA>`
(`enabled: false`) before B8, because the bridge serves only an account it knows.

| Step | What | Who |
|---|---|---|
| B4 | Build the box (below) | Claude, after the owner approves the deploy |
| B5 | Login on the brain: `ssh -F ~/.ssh/goldbot.conf -t goldbot-brain goldbot accounts set mt5-login-icm-probe` (hidden prompt) | **Owner** |
| B6 | Copy the login to the box without showing it (below) | Claude |
| B7 | First login: `sudo systemctl start goldbot-mt5-terminal@icm-probe`, then `goldbot-mt5 login icm-probe` (password in the box keyring as `mt5-icm-probe`; prints ok/failed only). VNC (0.3 steps 1 to 5) only if it fails | Claude (VNC fallback: **Owner**) |
| B8 | Bridge listen address and token (below) | Claude |
| B9 | Tunnel key, env file and tunnel unit on the brain (below) | Claude (root; security review) |
| B10 | Enable the box's bridge and watchdog and the brain's tunnel; check `/health` and preflight | Claude |
| B11 | Cold restart of the box, recorded in the deploy note | Claude |

**B4, build** (on the box, inside `tmux new -s boot`):
```bash
curl -fsSLo mt5_bootstrap.sh https://raw.githubusercontent.com/engraamirkhan/goldbot/<SHA>/goldbot/ops/linux/mt5_bootstrap.sh
echo "<HASH>  mt5_bootstrap.sh" | sha256sum -c - && sudo bash mt5_bootstrap.sh <SHA> --account icm-probe
```
It installs the same units as 0.3, including `goldbot-mt5-terminal@.service` (the only launcher, `Restart=always`),
and enables `goldbot-mt5-terminal@icm-probe`, `goldbot-bridge@icm-probe` and `goldbot-bridge-watchdog@icm-probe.timer`.
Check: `systemctl is-enabled goldbot-mt5-terminal@icm-probe goldbot-bridge@icm-probe` prints `enabled` twice.
The terminal unit starts every terminal with **AutoTrading on**: before each start (after the one-terminal guard) it
runs `/usr/local/libexec/goldbot/mt5-experts-enable.sh` as mt5, which sets the `[Experts]` keys of `Config/common.ini`
(`AllowDllImport=0 Enabled=1 Account=1 Profile=1 Chart=0 Api=0 WebRequest=0`, the icm-demo terminal's own) while no
terminal runs, backs the file up to `~mt5/mt5-common-backup-<UTC>.ini` when it changes it, and leaves it alone when they
are set. A terminal with AutoTrading off refuses every order (10027): the bridge refuses entries itself
(`terminal_autotrading_off`) and its `/health` says `autotrading_off` (see "Terminal down"). Incident 2026-10-20:
icm-probe's common.ini had no `[Experts]` section. **Any terminal restart (crash, watchdog, reboot, deploy) turns
AutoTrading back on, so switching it off by hand in the terminal is not a lasting stop**: to stop trading use `/halt`
(or **Halt new entries** on the Overview); the kill switch closes everything. This script, the bridge probe and the
watchdog are root-owned copies that `goldbot-deploy` does NOT update (it never installs root-run code from the mt5
tree): a box picks up new ones only through `mt5-box-upgrade install` (0.5) or a rebuild. A newer bridge's unknown
`/health` token is logged by an older watchdog and never acted on.

**B6, login to the box** (from the Mac, one line; `export` writes to a pipe only):
`ssh -F ~/.ssh/goldbot.conf -o BatchMode=yes goldbot-brain goldbot accounts export mt5-login-icm-probe | ssh -F ~/.ssh/goldbot.conf -o BatchMode=yes goldbot-mt5-probe goldbot-mt5 accounts set mt5-login-icm-probe --stdin`

**B8, bridge address and token** (from the Mac; the token is made on the Mac, sent to both ends, never printed):
`printf 127.0.0.1:8765 | ssh -F ~/.ssh/goldbot.conf -o BatchMode=yes goldbot-mt5-probe goldbot-mt5 accounts set mt5-bridge-listen-icm-probe --stdin`
`t=$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '=\n'); printf %s "$t" | ssh -F ~/.ssh/goldbot.conf -o BatchMode=yes goldbot-mt5-probe goldbot-mt5 accounts set mt5-bridge-token-icm-probe --stdin && printf %s "$t" | ssh -F ~/.ssh/goldbot.conf -o BatchMode=yes goldbot-brain goldbot accounts set mt5-bridge-token-icm-probe --stdin; unset t`
`printf http://127.0.0.1:8766 | ssh -F ~/.ssh/goldbot.conf -o BatchMode=yes goldbot-brain goldbot accounts set mt5-bridge-url-icm-probe --stdin`
(Not `bridge-serve`: it prints the token on screen.)

**B9, the brain side** (on the brain, as root):
1. Nothing listens on 8766 yet: `ss -ltn 'sport = :8766'` shows only the header line.
2. Authorise the brain's tunnel key on the box (port 8765 only, unchanged):
   `sudo -u goldbot cat /var/lib/goldbot/.ssh/id_ed25519.pub`, then on the box `sudo goldbot-mt5-authorize '<that line>'`.
3. The env file, root-owned 0644 (the box's private address from the OCI console, typed on the brain only):
   `printf 'MT5_HOST=%s\nLOCAL_PORT=8766\n' '<probe box private ip>' | sudo install -m 644 -o root -g root /dev/stdin /etc/goldbot/bridge-icm-probe.env`
4. The tunnel template, if this brain was built before it existed: root downloads it at `<SHA>` and checks the
   sha256 you computed on the Mac (as for goldbot-deploy in 0.5), never from `/opt/goldbot`:
   `curl -fsSLo /root/goldbot-bridge-tunnel@.service https://raw.githubusercontent.com/engraamirkhan/goldbot/<SHA>/goldbot/ops/linux/systemd/goldbot-bridge-tunnel@.service && echo "<UNIT HASH>  /root/goldbot-bridge-tunnel@.service" | sha256sum -c - && sudo install -m 644 -o root -g root /root/goldbot-bridge-tunnel@.service /etc/systemd/system/ && sudo systemctl daemon-reload`

**B10, enable and check.** On the box: `sudo systemctl start goldbot-bridge@icm-probe` and
`curl -s 127.0.0.1:8765/health` (terminal state `ok`). On the brain:
`sudo systemctl enable --now goldbot-bridge-tunnel@icm-probe`, then `curl -s 127.0.0.1:8766/health` (the same state,
through the tunnel) and `goldbot run preflight --account icm-probe` (bridge_server_tz, the terminal's account, hedging all ok;
its `tunnel_service` line still looks at the icm-demo tunnel unit).
The tunnel unit refuses a missing or non-numeric `LOCAL_PORT`, and 8765 for any account but `icm-demo`
(`journalctl -u goldbot-bridge-tunnel@icm-probe -n 20`).

**B11, cold restart.** `sudo reboot` the box. Within 5 minutes, with no hands: `goldbot-xvfb`,
`goldbot-mt5-terminal@icm-probe` and `goldbot-bridge@icm-probe` active, exactly one `terminal64.exe`
(`pgrep -c -u mt5 -f '[t]erminal64[.]exe'` prints 1), `/health` ok on the box and through the brain's 8766. Record the
times in the deploy note. Later upgrades of this box use 0.5 "Attended MT5 box upgrade" with
`--account icm-probe` on every phase of `mt5-box-upgrade`.

**Failure and recovery on an account box.** Terminal down: "Terminal down" below, with the box's alias and account.
Tunnel down (`journalctl -u goldbot-bridge-tunnel@<account>`): it restarts by itself (0.3g); a wrong env file is
fixed by rewriting it (B9 step 3) and `sudo systemctl restart goldbot-bridge-tunnel@<account>`. Box lost (Oracle
reclaim, disk): rebuild with B4, then B6 to B11; the owner stores the password again (`goldbot-mt5 accounts add
<account>`), and VNC (B7 fallback) is needed only if `goldbot-mt5 login` fails on the fresh terminal.
`icm-demo` is not touched by any step here; if its engine shows `terminal:icm-demo` during this work, stop and check
that nothing listens on 8765 except `goldbot-bridge-tunnel.service`.

### 0.3c XAUUSD247 weekend lane (`vantage-247`, a second terminal on the Vantage box; ADR 0062)
**Retired 2026-10-31.** XAUUSD247 is listed on no Vantage demo. Do not run W1 to W8: the symbol is read through 0.3d
instead. The steps stay as the record of the design.

`vantage-247` is a Vantage Standard STP demo trading the 24/7 XAUUSD247 at the weekend only. Its window is Friday
21:00 to Sunday 21:00 UTC, and everything is flat at the Sunday cut. It runs on its own terminal at
`C:\MT5\Vantage247` beside vantage-demo's `C:\MT5\ICMarkets` on `goldbot-mt5-vantage` (same Wine prefix). Its bridge
listens on the box's `127.0.0.1:8766`.

**Credentials: nothing to do.** The owner stored the login and password on the Vantage box (2026-10-31) as
`mt5-login-vantage-247` and `mt5-vantage-247`. These are the key names that `goldbot-mt5 login` and the bridge read.
If they ever have to be stored again, the owner runs this on the box:
`goldbot-mt5 accounts add vantage-247`. It prompts for the login, then the password, which is never echoed.
On a machine with a direct terminal the same command is `python -m goldbot.ops.accounts add vantage-247`.
Nobody types a login or password anywhere else.

`<SHA>` and `<HASH>` work as in 0.3. The `vantage-247` entry must be on `main` at `<SHA>` with `enabled: false`.

| Step | What | Who |
|---|---|---|
| W1 | Second terminal, on the box (below) | Claude, after the owner approves the deploy |
| W2 | Login copied to the brain: `ssh -F ~/.ssh/goldbot.conf -o BatchMode=yes goldbot-mt5-vantage goldbot-mt5 accounts export mt5-login-vantage-247 \| ssh -F ~/.ssh/goldbot.conf -o BatchMode=yes goldbot-brain goldbot accounts set mt5-login-vantage-247 --stdin` | Claude |
| W3 | First start and login from the keyring: `sudo systemctl start goldbot-mt5-terminal@vantage-247`, then `goldbot-mt5 login vantage-247 --dismiss-wizard` (prints ok or failed, never the login). It fails only if this install has no Vantage server list: then open an account once over VNC (File > Open an Account > Vantage > `VantageMarkets-Demo`), and retry | Claude |
| W4 | Bridge address and token, as B8 with `vantage-247`: listen `127.0.0.1:8766` on the box, `mt5-bridge-url-vantage-247` = `http://127.0.0.1:8769` on the brain | Claude |
| W5 | Tunnel key, env file and tunnel drop-in on the brain (below) | Claude (root; security review) |
| W6 | `sudo systemctl start goldbot-bridge@vantage-247 goldbot-bridge-watchdog@vantage-247.timer` on the box; on the brain `sudo systemctl enable --now goldbot-bridge-tunnel@vantage-247`, `curl -s 127.0.0.1:8769/health` ok | Claude |
| W7 | `python -m goldbot.ops.symbol_check vantage-247` on the brain prints `ok` (XAUUSD247 listed, contract 1, trading on; swap and margin printed for the record); `server` in accounts.yaml matches the terminal (`goldbot run preflight --account vantage-247`) | Claude |
| W8 | The research director records WKS0 and WKI0 in the registry (family arms_weekend_247), then a one-line change `enabled: true` and `goldbot-engine@vantage-247` | Research director; Claude |

**W1, second terminal** (on the box, inside `tmux new -s boot`). It runs no apt, Wine or Python step and restarts
nothing of vantage-demo:
```bash
curl -fsSLo mt5_bootstrap.sh https://raw.githubusercontent.com/engraamirkhan/goldbot/<SHA>/goldbot/ops/linux/mt5_bootstrap.sh
echo "<HASH>  mt5_bootstrap.sh" | sha256sum -c - && sudo bash mt5_bootstrap.sh <SHA> --account vantage-247 --instance Vantage247 --port 8766 --beside vantage-demo
```
What it does:
- Refuses to run unless the box was built and has 500 MB available.
- Writes the drop-ins under `/etc/systemd/system/goldbot-*@vantage-247.service.d/goldbot-instance.conf`:
  - the install dir;
  - a one-terminal guard and an AutoTrading edit for that install only;
  - the bridge's wait for that terminal;
  - the watchdog probing port 8766.
- Writes vantage-demo's drop-ins, which narrow its guards to `ICMarkets`. Without them, vantage-demo's terminal would
  refuse to restart while vantage-247's terminal runs.
- Installs the terminal and copies vantage-demo's `Config/servers.dat` into it.
- Enables vantage-247's units without starting them.

The shared templates are not changed. The run also installs the new `goldbot-mt5-authorize`, which takes the bridge
ports and replaces the key's line instead of appending one.

**Undo, in this order:**
1. On the box, stop the lane before removing anything:
   `sudo systemctl disable --now goldbot-bridge-watchdog@vantage-247.timer goldbot-bridge@vantage-247 goldbot-mt5-terminal@vantage-247`.
2. Remove both accounts' drop-ins:
   `sudo rm -f /etc/systemd/system/goldbot-{mt5-terminal,bridge,bridge-watchdog}@vantage-247.service.d/goldbot-instance.conf /etc/systemd/system/goldbot-{mt5-terminal,bridge}@vantage-demo.service.d/goldbot-instance.conf && sudo systemctl daemon-reload`.
3. Narrow the key back to 8765 only: `sudo goldbot-mt5-authorize '<the brain key line>'`.
4. On the brain:
   `sudo systemctl disable --now goldbot-bridge-tunnel@vantage-247 && sudo rm -f /etc/goldbot/bridge-vantage-247.env /etc/systemd/system/goldbot-bridge-tunnel@vantage-247.service.d/goldbot-instance.conf && sudo systemctl daemon-reload`.
5. In config, set `enabled: false` on vantage-247 (if it was on) and restart its engine unit.

vantage-demo is never restarted by these steps. Its default guards apply again at its next restart.

Check:
- `systemctl cat goldbot-mt5-terminal@vantage-247` shows the drop-in.
- After W3, `pgrep -a -u mt5 -f 'MT5.Vantage247.[t]erminal64[.]exe'` shows one terminal.
- After W3's login, restart the new terminal once: `sudo systemctl restart goldbot-mt5-terminal@vantage-247`. The
  terminal writes `Config/common.ini` on its first exit, and its unit sets AutoTrading on in that file at the next
  start. Then `curl -s 127.0.0.1:8766/health` must not say `autotrading_off`.
- vantage-demo's `/health` on 8765 stays `ok` throughout.
- `mt5-box-upgrade` refuses every phase on this box (it detects the drop-ins). Upgrade the box by hand.

**W5, the brain side** (as root):
1. Check that nothing listens on the brain's 8769: `ss -ltn 'sport = :8769'` prints only the header line.
2. On the box, authorise the brain's key for both bridges on one line. This replaces the old 8765-only line:
   `sudo goldbot-mt5-authorize '<the brain key line>' 8765 8766`.
   Then check it: `sudo grep -c 'permitopen="127.0.0.1:8766"' ~mt5/.ssh/authorized_keys` must print `1`. A `0`
   means the old wrapper is still installed: rerun W1 (it installs the new one).
3. Write the env file: `printf 'MT5_HOST=%s\nLOCAL_PORT=8769\n' '<vantage box private ip>' | sudo install -m 644 -o root -g root /dev/stdin /etc/goldbot/bridge-vantage-247.env`.
4. Point the box end of the tunnel at 8766 with a drop-in. The template forwards to 8765:
   `sudo install -d -m 755 /etc/systemd/system/goldbot-bridge-tunnel@vantage-247.service.d && printf '%s\n' '[Service]' 'ExecStart=' 'ExecStart=/usr/bin/ssh -N -i /var/lib/goldbot/.ssh/id_ed25519 -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o StrictHostKeyChecking=accept-new -L 127.0.0.1:${LOCAL_PORT}:127.0.0.1:8766 mt5@${MT5_HOST}' | sudo install -m 644 -o root -g root /dev/stdin /etc/systemd/system/goldbot-bridge-tunnel@vantage-247.service.d/goldbot-instance.conf && sudo systemctl daemon-reload`

**At the weekend.** The health line `weekend_247` reports the lane:
- inside the window, `in its window, N open`;
- outside it, `outside its window, 0 open`.

It FAILs on an engine state older than 10 min inside the window, or on a position still open 15 min after the Sunday
cut. The engine retries the flatten every refresh. To close by hand, use `/halt` and the kill switch, as on every
account. The weekday checks (`engine:`, `terminal:`) call the weekend "market closed" for every account, this one
included.

### 0.3d Observe-only live account (`vantage-live-obs`, a third terminal on the Vantage box; ADR 0063)
**Retired 2026-10-31: the weekend demo of 0.3c.** XAUUSD247 is listed on no Vantage demo server, so `vantage-247`
stays `enabled: false` for good, and its terminal units are stopped (step O1 below). Its config and code stay, tested.

`vantage-live-obs` is the owner's **live** Vantage account, read and never traded. Its terminal logs in with the MT5
**investor (read-only) password**, so Vantage rejects any order. On top of that:
- The account is never enabled, never unlocked, and never loaded by an engine, arm or allocator.
- The bridge serves an allowlist only: bars, ticks, symbol terms and the account read (no positions, history or
  orders). It is observe-only from the account's `kind` and from `GOLDBOT_BRIDGE_OBSERVE_ONLY=1` in its unit, and either
  one is enough.
- **Shared login.** `vantage-live` (a trading account, off) may be this same real account. A trading account whose
  keyring login and server equal this one's is refused by `unlock-live` and by its own bridge's start. To trade the
  account one day, change `kind` here instead (see Reversal).
- An observe_only block edited to trade (`enabled: true`, probes, arms, ...) is dropped at load, alone, with an ERROR,
  and the `observe` health line WARNs `refused at load`.
- The bridge serves nothing while the terminal reports that trading is allowed (a master-password login).
- The brain's client refuses every order call before it sends anything.

The collector `goldbot-observe@vantage-live-obs` on the brain records XAUUSD247 and the account's weekday XAUUSD into
the local store. It writes M1 bars, a quote every 15 s (every 5 s from Friday 21:00 to Sunday 21:00 UTC) and the
symbol terms. Nothing is published.

**The owner's one command** (on the Mac; it prompts on the Vantage box, and nothing is echoed or written to a file):
```bash
ssh -t -F ~/.ssh/goldbot.conf goldbot-mt5-vantage goldbot-mt5 accounts add vantage-live-obs
```
It asks for three things:
1. The live server name, exactly as MT5 shows it (in the Vantage welcome email or the terminal's account list).
2. The login number.
3. The **investor (read-only) password, not the master password**. In MT5 the investor password is set under Tools >
   Options > Server > Change, or in the Vantage client portal.

All three go to the box keyring (`mt5-server-`, `mt5-login-` and `mt5-vantage-live-obs`). None of them goes to git.

**Ports.** On the box the bridge uses 8767. 8765 is vantage-demo's, and 8766 belonged to the retired vantage-247. On
the brain the tunnel uses 8770: 8765 to 8767 are taken, and 8768 (icm-depth) and 8769 (vantage-247) are reserved.

**Memory (checked 2026-10-31).** The box has 1959 MB with 1089 MB available. Two terminals are running: vantage-demo
(107 MB) and the idle vantage-247 (136 MB). A terminal and its bridge take about 320 MB. After O1 and O2 about 900 MB
should remain available, well above the bootstrap's 500 MB floor. The installer prints MemAvailable before and after.

Claude runs everything after the owner's command with `~/bin/goldbot-observe-install` from the Mac (`--dry-run`
first; it is not in the repo). Each step prints `ok` or FAIL with its undo:

| Step | What |
|---|---|
| O0 | Read-only checks. The brain and the box run a commit that lists `vantage-live-obs` (`kind: observe_only`, `enabled: false`). The three keyring entries exist on the box. 8767 and 8770 are free. vantage-demo's 8765 is ok. |
| O1 | Retire vantage-247's units: `sudo systemctl disable --now goldbot-bridge-watchdog@vantage-247.timer goldbot-bridge@vantage-247 goldbot-mt5-terminal@vantage-247`. Its drop-ins and install stay. |
| O2 | Third terminal, as 0.3c W1 with `--account vantage-live-obs --instance VantageObs --port 8767 --beside vantage-demo`. Then the bridge's observe-only drop-in: `/etc/systemd/system/goldbot-bridge@vantage-live-obs.service.d/observe-only.conf` = `[Service]` `Environment=GOLDBOT_BRIDGE_OBSERVE_ONLY=1`. |
| O3 | Start the terminal, then `goldbot-mt5 login vantage-live-obs --dismiss-wizard`. It prints `ok` only if the terminal reports that trading is disallowed. A master password prints `failed: ... master password`: the owner reruns `add`. Then one restart (common.ini). |
| O4 | As 0.3c W4: listen `127.0.0.1:8767` on the box, `mt5-bridge-url-vantage-live-obs` = `http://127.0.0.1:8770` on the brain. The token is piped to both ends. |
| O5 | As 0.3c W5. Authorise the tunnel key for `8765 8767` (8766 is dropped). Write `/etc/goldbot/bridge-vantage-live-obs.env` with `LOCAL_PORT=8770`, and the tunnel drop-in to `127.0.0.1:8767`. |
| O6 | Start the bridge and its watchdog, then the tunnel. `/health` on 8767 and on 8770 must be `ok`, show `"observe_only": true` and list no `place_order`, `modify` or `close`. |
| O7 | Proof on the brain: a `place_order` posted through the tunnel gets 403 `observe_only`, and `RemoteBroker(observe_only=True)` raises before sending. |
| O8 | Install `goldbot-observe@.service`, then `sudo systemctl enable --now goldbot-observe@vantage-live-obs`. `state/observe_vantage-live-obs.json` must say `"connected": true`. |

**Health.** The `observe` line says `vantage-live-obs: observe only, never trades: connected; XAUUSD247 last bar 1 min
old, spread 0.35; XAUUSD ...`. It only ever WARNs: when the collector has been silent for 5 min, the bridge cannot be
reached, or XAUUSD247 has had no new bar for 15 min. The account never appears in the trading lines (`engine:`,
`terminal:`, the dashboard's accounts, the phase gates or the finance ledger).

**Where the data goes (brain, local only).**
- `data/observe_bars_1m/source=vantage-live-obs/symbol={XAUUSD247,XAUUSD}`
- `data/observe_ticks/...` (bid, ask, spread, sampled_utc)
- `state/observe/vantage-live-obs/specs.jsonl` (contract size, sessions, swap, stops level; a line when they change)

**Undo, in this order:**
1. On the brain: `sudo systemctl disable --now goldbot-observe@vantage-live-obs goldbot-bridge-tunnel@vantage-live-obs`.
2. On the box: `sudo systemctl disable --now goldbot-bridge-watchdog@vantage-live-obs.timer goldbot-bridge@vantage-live-obs goldbot-mt5-terminal@vantage-live-obs`,
   then `sudo rm -rf /etc/systemd/system/goldbot-{mt5-terminal,bridge,bridge-watchdog}@vantage-live-obs.service.d && sudo systemctl daemon-reload`.
3. Narrow the key back to 8765 only: `sudo goldbot-mt5-authorize '<the brain key line>' 8765`.
4. The credentials stay in the box keyring, where nothing reads them once the units are off. To make them useless,
   the owner changes the investor password in MT5 or in the Vantage portal.

**Reversal (trading this account).** Never by editing this block. An order on it needs all four of these:
- a qualified family (ADR 0061);
- a reviewed change of `kind` (trading-safety and security review);
- the owner's master-password login and `unlock-live`;
- the phase gate.

### 0.3e Re-host an MT5 box (a new VM for the same account)
Use this when a box must move to another VM: a shape OCI will not resize in place (an E2.1.Micro cannot become an
E4/E5.Flex: "hardware series not compatible"), a lost or degraded host, or a region move. First use: `icm-probe` from
the E2.1.Micro `goldbot-mt5-probe` to an E5.Flex like `goldbot-mt5-vantage` (incident 2026-11-02 multi-instrument,
item 10). The account, its broker positions, its brain engine, its tunnel port and its bridge token do not change;
only the box behind the tunnel does. Names below: `<old>` / `<new>` are SSH aliases in `~/.ssh/goldbot.conf`,
`<account>` the account id. No address, OCID, login or token goes into the repo, a commit or a chat.

**Spend and roles.** A paid shape needs the owner's approval with the real monthly figure, and the overlap counts:
while the old box is kept stopped, its boot volume still bills above the free 200 GB of block storage. Leave the new
boot volume at the image default (47 GB) so the total is unchanged once the old box is terminated. OCI writes (launch,
stop, start, terminate) are run by the owner as one line, a script under `~/tmp` that prints no OCIDs; read-only
`oci ... --query` and everything over SSH are Claude's. Terminating the old box is the owner's call, after 7 days.

**When.** Steps R1 to R8 change nothing the engine uses and can run at any time. The switch (R9 to R12) runs in the
daily break (22:00 to 23:00 UTC) or at the weekend. Open positions carry over: they live at the broker under the same
login, keep their broker-side stops, and the engine reconciles them on start through the new bridge. Still prefer a
moment with none open, because the engine has no exit path for the 2 to 5 minutes of the switch.

| Step | What |
|---|---|
| R1 | Launch: the owner runs the launch script (copies the source box's image, subnet and SSH key; prints the new public and private IP when RUNNING). |
| R2 | SSH alias for `<new>` on the Mac from the saved IPs; first connect with `accept-new`. |
| R3 | `<SHA>` = the commit `<old>` runs (`ssh <old> 'sudo -u mt5 git -C /opt/goldbot rev-parse HEAD'`), on `main`; `<HASH>` = `git show <SHA>:goldbot/ops/linux/mt5_bootstrap.sh \| shasum -a 256` on the Mac. Same commit = same bridge protocol as today. |
| R4 | Build `<new>` exactly as 0.3b B4 (`--account <account>`, inside `tmux new -s boot`). It installs the swapfile, the units, the watchdog, the probe and the root-owned `goldbot-deploy` from root's own clone at `<SHA>`. Do not start the terminal yet. |
| R5 | Carry the account over box to box through the Mac, never to disk or screen: the secret store (`/opt/goldbot/state/.secrets.json`: only this account's password, login, bridge listen address and token, so the brain's token stays valid), and the terminal's `Config/servers.dat` (the broker server list, so no VNC "Open an Account") and `Config/common.ini` (`[Charts] MaxBars`, 0.5 "Multi-instrument"). Never copy `accounts.dat`. Check the key names only (never values), and that `MaxBars` reads the same on both boxes (100 000 bars). |
| R6 | First login: `sudo systemctl start goldbot-mt5-terminal@<account>`, then `goldbot-mt5 login <account>` (ok/failed only). VNC (0.3 steps 1 to 5) only if it fails. Both terminals are logged in to the same account for a while; that is allowed and harmless, the engine still talks only to `<old>`. |
| R7 | Start the bridge; `/health` ok on `<new>`'s 127.0.0.1:8765; `journalctl -u goldbot-bridge@<account> \| grep "not served"` empty; root-owned scripts and units match `<old>` (sha256 lists diffed); the rollback floor copied from `<old>`. |
| R8 | Cold restart (0.3b B11) of `<new>`: within 5 minutes, no hands, one `terminal64.exe` and `/health` ok. Then authorise the brain's tunnel key on `<new>` (`goldbot-mt5-authorize`) and add `<new>`'s host key to the brain's tunnel `known_hosts` under its private IP (no trust-on-first-use on the private hop). |
| R9 | Switch, in the break: stop `goldbot-engine@<account>` on the brain; on `<old>` stop and disable the watchdog timer, bridge and terminal (nothing restarts them on a reboot). |
| R10 | On the brain rewrite `/etc/goldbot/bridge-<account>.env` with `<new>`'s private IP (same `LOCAL_PORT`), restart `goldbot-bridge-tunnel@<account>`; `curl -s 127.0.0.1:<LOCAL_PORT>/health` ok; `goldbot run preflight --account <account>` ok. |
| R11 | Start `goldbot-engine@<account>`; positions reconciled (engine journal), `goldbot run health` shows `bridge:`, `terminal:` and `symbols:<account>` ok, the dashboard's entry status for the account matches before the switch. |
| R12 | After 15 minutes or more with every book on: CPU pressure on `<new>` (`/proc/pressure/cpu`, `some avg300`) under 20 % and `vmstat 5 3` steal low. Record times and numbers in the deploy note. |
| R13 | Rename aliases: `<old>` becomes `<old>-old`, `<new>` also answers to `<old>` (scripts and this RUNBOOK keep working). The owner stops (not terminates) the old VM with the stop script. Terminate after 7 days: owner's call. |

**Rollback** (any of R10 to R12 fails, or within the 7 days): stop `goldbot-engine@<account>`; stop and disable the
bridge, terminal and watchdog on `<new>`; if the old VM is stopped the owner starts it (start script); on `<old>`
`sudo systemctl enable --now goldbot-mt5-terminal@<account> goldbot-bridge@<account> goldbot-bridge-watchdog@<account>.timer`;
rewrite the brain's env file with `<old>`'s private IP, restart the tunnel, check `/health` and preflight, start the
engine. The secrets on `<old>` were never changed, so it logs in as before.

**Failure modes and detection.** A refused login on `<new>` (`-6` latched): "Terminal down" and the refusal-mark rules
in 0.3 apply unchanged; never retry a refused password in a loop. Tunnel to the wrong host or a missing key: the tunnel
unit restarts every 5 s and the brain pages `FAIL bridge:<account>` after 5 min; roll back. Two terminals left on
after the switch: `<old>`'s units are disabled in R9 and the VM is stopped in R13; `pgrep -c -u mt5 -f '[t]erminal64[.]exe'`
on `<old>` prints 0 before R13.

### 0.3f Bridge host reclaimed (an MT5 box lost; red-team 2026-12-07 F10)
The paid MT5 boxes can be stopped or terminated by the provider when the paid plan lapses (boot volume included).
The owner declined the paid plan on 2026-12-15 (focus directive: box-learn-v1 only, no added spend), so a reclaim is
EXPECTED, not an incident to fight: the lost account reads `reclaimed:<account>` in health (no FAIL, no page), its
entries stop, every other account keeps trading and exiting. **Rebuild a box from the stored wine backup only once a
strategy is proven** (box-learn-v1 passing its pre-registered read), never to restore volume. Names: `<alias>` is the box's SSH alias in `~/.ssh/goldbot.conf`,
`<account>` the account id. No address, OCID, login, password or token goes into the repo, a commit or a chat.

**What still protects the money.** Only what rests with the broker: each position's stop and target. Without its
box, an account's engine cannot close, trail or reconcile anything; the broker's stop and target still fire.
Demo accounts only today; a real-money account would add the owner's MT5 app as the last resort.

**Before (Claude-run; P1 once, then weekly until the decision; security M1 2026-12-07: daily only once a measured
upload of every box takes under 10 minutes).**
| Step | What | Pass |
|---|---|---|
| P1 | Back up every box: on the operator machine `scripts/mt5_box_backup.sh <alias> ...` after 21:00 UTC or at the weekend (it refuses Mon-Fri 07:00-21:00 UTC: the bridge shares the CPU). First `--measure <alias>` (read-only `du`): the Object Storage budget is 20 GB with a warning at 15 GB (`object_storage`). Each box sends two parts, `wine` (Windows Python, the MT5 terminals, their server lists and settings) and `system` (goldbot units and drop-ins, `/etc/goldbot`, root-owned scripts), through the brain's append-only restic key, under restic host `mt5-box-<alias>`, as plain tar so restic deduplicates unchanged files; `scripts/backup_retention.sh` keeps 7 daily and 4 weekly per box and part. Never in it: the terminal's saved logins (`accounts.dat`), the goldbot secret store, keyrings, ssh and VNC files; an archive holding one of those names, a Wine prefix whose `user.reg` holds a Windows `Credential Manager` store, a truncated stream (the brain re-checks the operator's byte count and SHA-256) or one without `terminal64.exe` is never sent. The snapshots still name the broker accounts (MT5 logins in the terminals' settings): identifier-bearing, so a `dump` is never written to the repo, an issue, a chat or any shared place.  When a long single stream keeps resetting (every attempt from the Mac, 2026-12-11), send the wine part with `scripts/mt5_box_backup_staged.sh <alias>`: the same tar, excludes and checks, staged as a file on the box, pulled and pushed with retried `rsync --partial`, SHA-256 equal at each hop, stored by the brain from its local copy. | every part prints `stored`; on the brain `state/box_backup_last.json` has `"ok": true` per box and part |
| P2 | Integrity drill (no VM needed): on the brain `.venv/bin/python -m goldbot.ops.box_backup dump --box <alias> --part wine \| tar -tf - \| grep -c terminal64.exe` | at least 1 |
| P3 | Protection: on the brain `sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.protection_check'` (read-only: the bridge's `account_positions` through a positions-only client that refuses every other method itself; every enabled account, demo and real) | exit 0: every open position on every enabled account has a broker stop and target |
| P4 | Credentials: each account's MT5 password and login exist only in its box's secret store. Confirm (key names only) that a second copy exists outside the box (owner's password manager), else a rebuilt box cannot log in without the owner | written yes/no per account in the ops notes |

**Detection.** On the brain `bridge:<account>` FAILs and Telegram pages after 5 minutes (the tunnel restarts every
5 s and finds nothing); `terminal:<account>` and `engine:<account>` follow; the rule-4 block of any deploy shows the
account FAIL on `bridge` and `positions`. The provider also emails the owner. Confirm it is a reclaim, not a crash:
`ssh -F ~/.ssh/goldbot.conf -o ConnectTimeout=15 <alias> true` fails, and the read-only OCI query (owner's CLI
profile, Claude may run it) shows the instance STOPPED or TERMINATED. The brain holds no provider credentials, so
it cannot tell a reclaim from a crash by itself: the operator records the conclusion (step 2 below), and health
reads the account as reclaimed only while that record exists AND the bridge does not answer
(goldbot/ops/checks/reclaim.py).

**First 15 minutes.**
1. `protection_check` on the brain (P3). For the lost account it cannot ask the broker and falls back to the engine's
   last state: `UNKNOWN - bridge did not answer ...; engine state N min old lists K open, J with a stop; targets
   unknown`. Every listed position must have a stop. A position without one: on demo, accept and record it in the
   incident (it closes at the broker's stop-out at worst); on a real-money account the owner sets it in the MT5 app.
2. Record the reclaim and stop the lost account's engine and tunnel (this is the per-account entry halt: the
   engine unit of that account only; RiskGate, limits and every other account untouched; open positions keep their
   broker stop and target; the supervisor keeps counting the account's last exposure from
   `state/engine_<account>.json`, leave it). On the brain, `<cause>` one of `provider-terminated`,
   `provider-stopped`, `provider-reclaimed`, `<box>` the box's short alias name (never an address):
   `sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.reclaim mark <account> --cause <cause> --box <box>'`
   then `sudo systemctl disable --now goldbot-engine@<account> goldbot-bridge-tunnel@<account>`. For `icm-demo` the
   tunnel is the unit without an instance, `goldbot-bridge-tunnel.service`. Left enabled it does no harm: it retries
   the lost host every 2 minutes, and health `tunnel:<account>` reads ok while the record exists (0.3g).
   Health then shows one line, `reclaimed:<account>`, instead of the account's checks (and drops the box's
   `checkout_drift:mt5:` and `mt5_terminal` lines). It is OK when the engine's last rows show no open position or
   every one with a broker stop AND target (`sl`, `tp` in `open_risk_positions`); it WARNs, told once on Telegram,
   when one lacks either (set it in the broker's web or mobile terminal, or on demo accept and record it), when the
   rows are incomplete, or while the engine still writes its state (do the `systemctl` above). On a real-money
   account an unproven position FAILs, CRITICAL. The scheduler's bridge jobs (feed_reconcile, broker_ledger,
   tick_record, tick_record_winter) still try the bridge and report a marked demo account `skipped: reclaimed` when
   it does not answer (incident 2026-12-22; the disabled tunnel refuses at once, so no timeout is spent), and
   `learning:broker_m1_capture` WARNs while the reference account is reclaimed. A `job:<name>` FAIL from a run before
   the mark clears at the job's next slot, or now: `sudo systemctl start goldbot-run-job@<name>`, one job at a time.
   Any new job that reads a bridge uses `goldbot.ops.jobs._reclaimed` the same way. A record whose bridge answers again WARNs and the account is
   judged as usual: after a rebuild (B5 passed, engine enabled) clear it:
   `sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.reclaim clear <account>'`.
3. Postmortem file `docs/incidents/<date>-<account>-host-reclaimed.md` from the template; minutes lost per account
   count from the first `bridge:` FAIL.

**Rebuild (only once a strategy is proven; SLO: trading again within 1 hour of the decision to rebuild).**
| Step | What |
|---|---|
| B1 | A host: the owner launches one (paid shapes need his approval with the monthly figure; the Always Free E2.1.Micro costs nothing but carries one terminal only and starved the bridge before: incident 2026-11-02). One-line script, no OCIDs printed. |
| B2 | Bootstrap as 0.3b B4 at the commit the old box ran (its last deploy log in `~/tmp/deploy-*/<alias>.log`, else the brain's commit). |
| B3 | Restore the Wine prefix when the fresh install lacks what the backup has (the broker server list, chart settings, a LiveUpdate already applied): with the terminal and bridge units stopped on the new box, `ssh -F ~/.ssh/goldbot.conf goldbot-brain "sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.box_backup dump --box <old-alias> --part wine'" \| ssh -F ~/.ssh/goldbot.conf <new-alias> 'sudo -u mt5 -H tar -xf - -C /home/mt5'`. The `system` part is a reference only: root-owned files come from root's own clone (B2), never from a backup; diff the unit drop-ins (`mt5-instance.sh` ports) against it. |
| B4 | Secrets, through the operator machine and never to disk or screen: the account's login and password (P4) and the bridge token the brain already holds (`mt5-bridge-token-<account>`), as 0.3e R5. Then 0.3e R6 (first login) to R11 (tunnel env with the new private IP, preflight, engine start). |
| B5 | Rule 4 for the account (`deploy_check`, 0.5) and P3 `protection_check` exit 0. Record the times in the incident. Then, the first weekend after the rebuild (or now if it is a weekend): restart the account's engine between Friday close and Sunday open and confirm health `entry_status:<account>` shows no `calendar_unavailable ... newest fetch` FAIL (TIER1-CALENDAR-WEEKEND-CLOCK live leg). |

**Failure modes.** No backup for the box (P1 never ran or failed): fresh bootstrap only, the broker server list is
added over VNC (0.3), about 30 minutes more. Backup older than the box's last LiveUpdate: the terminal updates itself
on first start (allowed; the LiveUpdate hook finishes it). The password exists nowhere else (P4 "no"): the account
cannot be logged in until the owner enters it once (`python -m goldbot.ops.accounts add <account>` prompt on the new
box) or a new demo account replaces it. Object Storage near full: run the monthly retention first (0.6).

### 0.3g The tunnel to a box: retries, health line, installing the unit

The brain's tunnel (`goldbot-bridge-tunnel.service` for `icm-demo`, `goldbot-bridge-tunnel@<account>` for the others) never
gives up. It retries every 5 s for the first 10 minutes of an outage, then every 2 minutes. So a box that comes back
after a long outage is reached within about 2 minutes with nothing to do, and one with a new address at once
(`sudo goldbot-tunnel <ip>`, or the env file and a restart, 0.3e R10). To skip the wait: `sudo systemctl stop` the
unit, then `start` it (a `restart` alone keeps the wait).

| `tunnel:<account>` says | Do |
| --- | --- |
| fail `no connection holds to the MT5 box` | `journalctl -u <unit> -n 20`. `No route to host` or a timeout: the box is down or reclaimed (0.3f; once recorded, the line reads ok). `Permission denied`: authorise the brain's key again (0.3b B9). `REMOTE HOST IDENTIFICATION HAS CHANGED`: a rebuilt box on its old address; check its key on the box, then replace it in the tunnel's `known_hosts` (0.3e R8). |
| fail `the unit is inactive though enabled` | Somebody stopped it: `sudo systemctl start <unit>`. |
| ok `first try, not proven ...` | Look again a minute later. |
| warn `the installed unit tries every 5 s for ever` | Install the unit, below. |
| ok `expected, ... recorded as reclaimed` | Nothing. |

**A deploy never installs units** (health `unit_drift` shows one that was forgotten, 0.9). A new brain gets them from `brain_bootstrap.sh`; a running one by this step, once per
change of the two files. Print the command on the operator machine, from the merged commit (it fills in the hashes):

```bash
SHA=$(git rev-parse origin/main); D=goldbot/ops/linux/systemd; for U in goldbot-bridge-tunnel.service goldbot-bridge-tunnel@.service; do echo "sudo curl -fsSLo /root/$U https://raw.githubusercontent.com/engraamirkhan/goldbot/$SHA/$D/$U && echo '$(git show $SHA:$D/$U | shasum -a 256 | cut -d' ' -f1)  /root/$U' | sudo sha256sum -c - && sudo systemd-analyze verify /root/$U && sudo install -m 644 -o root -g root /root/$U /etc/systemd/system/$U && sudo systemctl daemon-reload"; done
```

Run the two printed lines on the brain. No restart: a tunnel that is up stays up and takes the new unit at its next
start, a looping one at its next try. Check about 12 minutes later: `systemctl show goldbot-bridge-tunnel -p SubState -p NRestarts`
twice, a minute apart: at most one restart more, `start-pre` while it waits. Undo: the same step with the older commit.

### 0.4 The brain
```bash
ssh ubuntu@<brain public ip>
curl -fsSLo brain_bootstrap.sh https://raw.githubusercontent.com/engraamirkhan/goldbot/<SHA>/goldbot/ops/linux/brain_bootstrap.sh
echo "<HASH>  brain_bootstrap.sh" | sha256sum -c - && sudo bash brain_bootstrap.sh <SHA>   # ends with "brain installed"
```
`<SHA>` and `<HASH>` come from your Mac, in the goldbot folder (use a commit whose CI is green):
```bash
git fetch -q origin && S=$(git rev-parse origin/main) && echo "SHA $S" && echo "HASH $(git show $S:goldbot/ops/linux/brain_bootstrap.sh | shasum -a 256 | cut -c1-64)"
```
The `ssh-ed25519 ...` line of the tunnel key is about 10 lines above the end. To see it again:
`sudo cat /var/lib/goldbot/.ssh/id_ed25519.pub`.
On the MT5 box: `sudo goldbot-mt5-authorize '<that ssh-ed25519 line>'` (the key may only forward to the bridge).
Back on the brain:
```bash
sudo goldbot-tunnel <mt5 private ip>
goldbot run setup                              # guided: every secret and setting, in order (below)
```
`goldbot run setup` walks through nine steps. Each one says what the value is, where to get it, and what happens
without it. Secrets are hidden as you type and never shown again. Press Enter to keep a value that is already set, or
to skip an optional step. You can run it again at any time: it only asks about what you choose to change.

| Step | What | Where to get it |
| --- | --- | --- |
| 1 | MT5 demo login number and password (`icm-demo`) | IC Markets welcome email, or MT5 -> File -> Login to Trade Account |
| 2 | Bridge address (press Enter for `http://127.0.0.1:8765`) and bridge token | the token printed once by `bridge-serve` in 0.3 |
| 3 | Telegram bot token | @BotFather -> /newbot (section 2.8) |
| 4 | Your Telegram user id (the only user who may approve) | message @userinfobot |
| 5 | Dashboard owner email | your own address |
| 6, 7 | optional: `anthropic-api-key`, `github-token` | console.anthropic.com; GitHub fine-grained token for this repository, with Contents: read and write (bar sync, trial registry), Issues: read and write (comments on #34), Dependabot alerts: read (the findings check of open alerts) |
| 8 | Backups: namespace, region, bucket, restic password, writer keys | the console steps in 0.6 (skip now, run setup again later) |
| 9 | Outside alert: the ping URL (`deadman-url`) | healthchecks.io -> your check ("Outside alert" in section 6) |

Secrets go only into the secret store: on these VMs `/opt/goldbot/state/.secrets.json`, readable only by the
`goldbot` service user (a server has no desktop keyring); Oracle encrypts the disk at rest. Steps 4 and 5 are
written to `/opt/goldbot/config/settings.local.yaml` (mode 0600, on the VM only, never committed); the wizard
keeps every other line already in that file.

Dashboard: its public address comes from `goldbot-dashboard-tunnel`, which the bootstrap installs but does not start.
Start it once the owner account exists (2.10, over the ssh window in 2.7): section 2.7.

Check everything **before** starting the services:
```bash
goldbot run preflight
```
It changes nothing. Each line is ✅, ⚠️ or ❌; every ❌ prints the exact command that fixes it. It checks: the
settings load, the owner email, the Telegram token and allow-list, the tunnel service, the bridge address and token,
the bridge answering through the tunnel, the terminal logged in to the registered demo account (login, server, demo),
the dashboard build (`web/dist`), the database files being private (0600), backups (a warning only), the clock
(chrony), disk and memory, and the deploy timer. Fix and repeat until the last line says **READY**; it exits 1
while anything blocking is left. While an account's MT5 box is gone (health `reclaimed:<account>`), its four bridge
lines (`tunnel_service`, `bridge_config`, `bridge_health`, `terminal_account`) stay ❌ and READY is not reached: go on
once every other line is ✅.

By hand (if the wizard cannot be used), the same values:
```bash
goldbot accounts add icm-demo                  # MT5 login number, then password
goldbot accounts bridge-use icm-demo           # http://127.0.0.1:8765, the token from 0.3
goldbot accounts set telegram-bot-token        # from @BotFather (section 2.8)
goldbot accounts set anthropic-api-key         # optional: staff agents and headline scoring
goldbot accounts set github-token              # optional: bar sync and the shared trial registry
goldbot accounts set deadman-url              # the Healthchecks.io ping URL ("Outside alert" in section 6)
sudo -u goldbot nano /opt/goldbot/config/settings.local.yaml
#   auth: {owner_email: <you>}
#   telegram: {allowed_user_ids: [<your id>]}
```
then `sudo -u goldbot chmod 600 /opt/goldbot/config/settings.local.yaml`, and the backup keys as in 0.6.

Start everything (supervisor first):
```bash
sudo systemctl start goldbot-supervisor goldbot-api goldbot-telegram goldbot-news goldbot-scheduler
sudo systemctl start goldbot-engine@icm-demo
goldbot run health
```
`systemctl status goldbot-engine@icm-demo` shows a service; `journalctl -u goldbot-engine@icm-demo -f` follows its
log. If the bridge is unreachable the engine exits and restarts every 10 s; it trades nothing meanwhile, and open
positions keep their broker-side stop and target.

#### Bridge smoke (BACKLOG 1: one real 0.01-lot round trip, demo only)
Proves the brain can trade the demo terminal through the bridge: it prints the login (masked, `****123`), server,
balance and a live XAUUSD tick, then, after **your one click**, buys the minimum lot with a stop and target about
$1 away and closes it at once. It refuses anything but a demo account (exit 2).

Before you start, check all of these:
* the market is open: not the weekend, and not the daily break at 00:00 server time (21:00 UTC until 25 Oct,
  22:00 UTC after it);
* the MT5 box runs exactly the brain's commit: on the MT5 box run `sudo goldbot-deploy <sha>` with the commit the
  brain runs, never `latest`. Its bridge refuses the smoke's order unless the terminal reports a demo account. The
  smoke refuses (exit 4) unless both commits are known and equal;
* the engine has run once on this account: `state/risk_icm-demo.json` exists (the day start and high-water mark the
  limits are judged by);
* `state/classifier_icm-demo.json` shows `"class": "raw"` or `"standard"`. While it is missing or `unknown` the
  RiskGate refuses (exit 7) until a nightly `nightly_costs` run classifies the account (it runs every night while the
  class is unknown), unless the account declares `account_class` in `config/accounts.yaml` (icm-demo: `raw`), which
  is then the class from the first run;
* the supervisor is running (`systemctl is-active goldbot-supervisor` says `active`);
* no deploy is waiting for you: do **not** approve a Telegram *Deploy* until the smoke has finished.

Then, on the brain, inside `tmux` (so a dropped SSH connection cannot kill it mid-order):
```bash
tmux new -s smoke
sudo systemctl stop goldbot-engine@icm-demo     # the engine only: KEEP the supervisor running
sleep 160                                       # the smoke waits for the engine heartbeat to be 150 s old
goldbot run bridge-smoke icm-demo               # approve the card on Telegram or the dashboard within 90 s
sudo systemctl start goldbot-engine@icm-demo    # always start the engine; on exit 5 or 6 close the position first
```
Always start the engine again at the end. On exit 5 or 6 a smoke position may still be open, so close it first
(below), then start the engine.
Once it prints `sending BUY`, never press Ctrl-C and never close the SSH session until it prints its exit line: the
order may already be at the broker, and only the smoke itself looks for it and closes it. While the engine is stopped,
expect the health alert for the engine loop (`engine_loop:icm-demo` FAIL) on Telegram; it clears once the engine is
started again.

Paste the output on issue #34 (it never shows the full login). What each exit code means, and what to do:
* **0**: opened and closed. Nothing to do.
* **1**: failed with nothing left open. Either the broker rejected the order, or the fill's stop or target was
  missing or not what was sent (`closed, unverified`) and it was closed at once. A Python traceback before
  `sending BUY` also exits 1; then nothing was sent. Read the last lines and re-run once the cause is fixed.
* **2**: the terminal is not the demo account of `icm-demo`. Nothing was sent.
* **3**: not approved (no click within 90 s, or you rejected it). Nothing was sent.
* **4**: a precondition failed and nothing was sent. The usual causes: the engine is still running or its heartbeat
  is under 150 s old (wait and re-run); `state/risk_icm-demo.json` is missing (start the engine once); the calendar
  archive is empty (the scheduler's `calendar_archive` jobs, daily at 06:10 UTC and Sunday at 18:00 UTC, have not
  fetched the week yet); the supervisor is down (start it); another smoke holds the lock; the MT5 box runs another
  or an unknown commit; no bridge endpoint in the keyring.
* **5 LEFT OPEN**: a smoke position could not be closed after three tries (Telegram says so too). Close it
  **before** restarting the engine: re-run the smoke (it closes a leftover smoke position first, then stops if it
  cannot), or open the terminal over VNC (0.3) and close the position with magic 260199 by hand.
* **6 UNKNOWN**: the order call failed and no fill was found within 25 s (it is never sent twice). Look for a
  position with magic 260199: re-run the smoke (it closes a leftover first) or use VNC (0.3), and close it before
  restarting the engine.
* **7**: the RiskGate refused; the reasons are printed. Common ones: `account_class_unknown` (see above),
  `bridge_incompatible` (update the MT5 box), a halt, a cap, stale data, the news blackout.

The smoke's position is listed apart in the broker ledger (`smoke_positions`), not as a missing trade.

### 0.5 Daily use
Only your Mac's browser (the dashboard) and Telegram (the one-click Approve).

**Morning digest.** Every day at 06:45 UTC (before London; change it with `telegram.digest_at: "HH:MM"` in
`config/settings.local.yaml`) Telegram sends one short message:
* **status:** ✅ all good, or ⚠️ attention with the failing and warning health checks named (details: `goldbot run health`);
* **yesterday** (the trading day that ended at 22:00 UTC, 23:00 UK in summer; the same day the month total uses):
  proposals approved / rejected / expired, trades closed with net $ and R, the month so far, open positions now. A
  trade closed after 22:00 UTC counts on the next day. Saturday's digest shows Friday. Sunday's and Monday's say
  "Weekend: market closed", because Sunday evening's trades count on Monday and show in Tuesday's digest;
* **risk:** drawdown stage and % from peak, daily and weekly loss against the caps (these still reset at 00:00
  UTC), and any halt (yours, drift, supervisor, drawdown);
* **research:** the next pre-registered trial or the quarter's trial budget, and the best and worst attribution cell
  that is not noise;
* **for you:** approvals pending, the number of owner decisions open (see OWNER_GUIDE), and a deploy on offer.

It is sent once a day. If the Telegram service was down at 06:45 it sends the digest when it starts, if that is
within 6 hours; later than that it skips the day. A file it cannot read shows as "could not read" on that line
and the rest still arrives. It never contains account numbers or emails.

* **A deploy is done only when you can open the dashboard at its address and sign in** (sections 2.7 and 2.10 are part of it).

**Updates: one click on Telegram, or by hand.** Nothing is ever deployed without you.
* When a new version is merged and has passed CI, Telegram shows *New version ready* with the list of changes and
  **[Deploy] [Skip]**. Deploy restarts the services within a minute (never while an entry waits for your click; open
  positions keep their broker-side stops and the engine reconciles on start), checks every service is still running
  after 90 s, and **rolls back by itself** if not. Telegram then says *deployed* or *rolled back* with the reason.
* **No new version offered** (health `deploy_read` warns: no read of origin/GitHub for 2 h). The Telegram service
  checks every 10 min, read-only: `git ls-remote` for main and GitHub's compare and check-runs API. It never writes
  `/opt/goldbot/.git`, because the unit's ProtectSystem=strict sandbox does not allow it (incident 2026-11-10).
  1. `journalctl -u goldbot-telegram --since -3h | grep 'deploy check'` names the reason (one line per outage).
  2. Run the check in the same sandbox as the service:
     `sudo systemd-run --uid=goldbot -p ProtectSystem=strict -p ReadWritePaths=/opt/goldbot/state --wait --pipe -d /opt/goldbot /opt/goldbot/.venv/bin/python -m goldbot.ops.deploy check`.
     It prints JSON (an offer) or `null` and logs no warning when the check works. An offer it prints is recorded
     as pending, so Telegram does not show it again: deploy it with `sudo goldbot-deploy <sha>`, or wait for the next
     version.
  3. `exited 128`/`unable to access`: the brain cannot reach github.com (DNS, egress); `timed out`: the same, slower;
     `HTTPError 403`: GitHub's unauthenticated rate limit (60 an hour), which clears within the hour.
  4. Until it is fixed, deploy by hand: `sudo goldbot-deploy latest`. Never widen the unit's ReadWritePaths to `.git`.
* The MT5 box (terminal + bridge, rarely changed) is updated by hand only, always in its own unit so a dropped SSH
  session or a Ctrl-C cannot stop it half way:
  `sudo systemd-run --wait --unit goldbot-deploy-manual-$(date +%s) /usr/local/sbin/goldbot-deploy <sha>` when a
  release note mentions the bridge (`goldbot-deploy` itself also ignores INT and TERM once it starts switching).
  On an MT5 box the deploy passes only once every bridge that ran before answers GET /health (any terminal state)
  within 8 minutes of the switch and then stays up, un-restarted, 30 s more; the watcher keeps checking 90 s after
  the last answer. Otherwise it rolls back (incident 2026-11-02: "active" is not "serving" for a Wine bridge). The
  record says `bridge@<account> answers GET /health after N s`, with `terminal <state>` when the terminal is not ok
  (for example `not_logged_in`: log it in, a rollback would not help). `bridge /health not checked` means the box
  lacks `/usr/local/sbin/goldbot-bridge-probe` (install it: 0.3).
  After a rollback the old version's bridges must answer too; if not, the record is `failed` with
  `bridge@<account> not answering GET /health after the rollback either` (Telegram alerts). On the probe box that
  is the CPU, not the code: both versions time out on a starved terminal. Do not roll back further; follow
  "Bridge contention on an MT5 box" (cut the book list or give the box CPU).
  **Never deploy to the probe box (`goldbot-mt5-probe`) while its markets trade**: a bridge restart there costs about
  4 minutes without a bridge for 20 books. Deploy it at the weekend or in the daily break (about 22:00-23:00 UTC in winter,
  server midnight to 01:00), and the brain's engine for that account after the box.
  Its Windows-Python packages come only from `goldbot/ops/linux/mt5-bridge-requirements.txt`: exact versions and
  sha256 hashes rendered from `uv.lock` (`python scripts/bridge_requirements.py write`; CI fails when it is stale),
  wheels only. A deploy reinstalls them when `uv.lock` or that file changed. An MT5 box set up before this file
  existed (unpinned packages, maybe pydantic older than 2.12) should be brought onto it once, by hand, **with the book
  flat or at the weekend** (restarting the bridge cuts the engine off from the terminal for a moment):
  1. `sudo systemctl stop goldbot-bridge@icm-demo` (one unit per account; stop each). Wine cannot replace a
     pydantic_core file the running bridge has loaded, so a running bridge can leave a half-installed package.
  2. `sudo -u mt5 -H env WINEDEBUG=-all DISPLAY=:99 wine /home/mt5/.wine/drive_c/users/mt5/AppData/Local/Programs/Python/Python311/python.exe -m pip install --require-hashes --no-deps --only-binary :all: -r Z:/opt/goldbot/goldbot/ops/linux/mt5-bridge-requirements.txt`
     (the Windows Python by its full path, never a bare `wine python`, which runs any `python.exe` in the current
     directory first; a hash mismatch stops it with nothing changed: do not work around it, report it, it means a download was not
     what uv.lock recorded)
  3. `sudo -u mt5 -H env WINEDEBUG=-all DISPLAY=:99 wine /home/mt5/.wine/drive_c/users/mt5/AppData/Local/Programs/Python/Python311/python.exe -c "import pydantic, pydantic_core, MetaTrader5, goldbot.execution.bridge; print(pydantic.VERSION)"`
     must print 2.12 or newer and no error.
  4. `sudo systemctl start goldbot-bridge@icm-demo` (each account). Wait about 20 s, then
     `systemctl is-active goldbot-bridge@icm-demo` must print `active` and `systemctl show -p NRestarts
     goldbot-bridge@icm-demo` must not have gone up (the unit restarts itself every 10 s, so `active` alone can hide a
     crash loop). Finally run preflight on the brain: it checks the bridge answers through the tunnel.
* The Linux units set `GOLDBOT_ALLOW_PLAINTEXT=1` (the file secret store is deliberate there: no desktop keyring).
  `goldbot-deploy` does not install units: after this change, reinstall them (copy `goldbot/ops/linux/systemd/*` to
  `/etc/systemd/system`, `daemon-reload`, restart). Until then nothing breaks for reads of existing secrets; only a
  new `accounts set` from a unit environment would be refused.
* **MT5 boxes: bridges restart only for a bridge change, and not in market hours (ADR 0094).** A deploy whose
  commits change no bridge file (`goldbot/ops/bridge_files.py` `BRIDGE_FILES_RE`) moves the checkout and restarts
  nothing, once the target's start check says ok. The record says `no bridge file changed: checkout only`. If the
  check finds a problem, the record says `refused ... would not start (...)`, the old checkout stays and nothing
  restarted. A check that hangs past 300 s is refused the same way (`timed out`). A check that cannot run at all is
  refused too (`start check could not run (exit N...)`, ADR 0117): a box with no enabled bridge now refuses
  checkout-only deploys (exit 4), as does a full or read-only /tmp, unless an ADR 0117 exception applies (a rollback,
  a dependency change, a target without the start check). A failed checkout of the target (`checkout of the target
  failed`: `git status` as mt5 in /opt/goldbot) and, for a bridge change, tracked changes in the checkout are refused
  with nothing stopped. If the old checkout cannot be put
  back, the record is `failed ... checkout NOT restored`, and goldbot-deploy-all reports it: the bridges keep running,
  but fix the checkout (`git status` as mt5 in /opt/goldbot, then `sudo goldbot-deploy --rollback <running commit>`)
  before anything restarts them. Fix the cause it names, or run the same check by hand on the box:
  `sudo -u mt5 -H bash -c 'cd /opt/goldbot && env WINEDEBUG=-all DISPLAY=:99 wine /home/mt5/.wine/drive_c/users/mt5/AppData/Local/Programs/Python/Python311/python.exe -m goldbot.ops.bridge_files check <account>'`.
  A deploy that does change a bridge file is refused Mon-Fri 07:00-21:00 UTC with exit 75 and the record
  `refused: bridge files changed: bridge restarts are held in market hours ...`. Nothing changed: deploy again after
  21:00 UTC, or add `--now --live-fault "<reason>"` for a safety fix (an exit, risk or broken-bridge fix; a bare
  `--now` is refused since 2026-12-07 and the reason is written into the record). A `--rollback` is never held.
  `--now` exists only for a manual deploy with a target. The Telegram approval path (the brain's deploy timer)
  rejects it, and the MT5 boxes are not deployed by it. So an owner-approved safety fix that changes a bridge file
  waits until 21:00 UTC unless Claude deploys it with `goldbot-deploy-all <sha> --now --live-fault "<reason>"`.
  Before goldbot-deploy-all deploys the MT5 boxes it opens the brain's alert window (below). It deploys the boxes one
  at a time, the canary box (icm-probe) first, and holds every later box and the brain as soon as one box is not on
  the target.
* **Brain engines: not in the opens or on Friday evening, the canary verified (red-team 2026-12-07 F4/F8,
  trading-safety TS1/TS4).** A forward deploy on the brain is refused Mon-Fri 07:00-10:00 and 12:30-15:30 UTC (the
  London and New York opens) and Fri 20:00-22:00 UTC (before the weekend close) while an engine is enabled, unless
  `--live-fault "<reason>"` names the live fault it fixes. By hand it exits 75 with
  `refused: engine restarts are held in the London and New York opens ...` and nothing changed; deploy again after
  the window. A Telegram approval in the window is kept, told once as `refused ... the approval is kept and applied
  after the window`, and the deploy timer applies it when the window ends. A rollback is never held. The checkout is
  shared, so all engines still stop together for the switch; `icm-probe` then starts first, without blocking, and
  must show two completed passes (its loop heartbeat `state/heartbeat_engine-<account>.json`: started after the
  restart, `passes` at least 2) within 240 s of the restart. The other services and then the other engines come back
  back to back. No passes in time roll the whole deploy back with
  `engine@icm-probe: no completed pass within 240 s of its restart (the engines after it were not started on this
  version)`: read its journal (`journalctl -u goldbot-engine@icm-probe -n 200`). The cost is the canary's start for
  the other engines, once (record: `engine down N s; engine down per engine: icm-probe N s, ...`).
* **goldbot-deploy-all is bounded (incident of 2026-12-06 19:52, red-team F8).** Every ssh has `ConnectTimeout=15`,
  `ServerAliveInterval=15`, `ServerAliveCountMax=4` and an overall 600 s per host (the brain 600 s + 4 x 240 s, for
  its canary's passes). A host argument that is not an ssh alias (one starting with `-` included) stops the run. A host that does not answer in
  time prints `<host> TIMED OUT after N s`; the box's own deploy ignores the hang-up and finishes, so the box is
  then judged by its checkout and its last record (`state/deploys.jsonl`): on the target and `deployed`, the run
  goes on; anything else holds every later host. Rule 4 then adds 600 s, plus the recheck (at most 30 min,
  `GOLDBOT_RULE4_RECHECK_MAX_S`) and up to 2 x 300 s for the two checks over ssh: a run ends at most about 50 min
  after the brain's record; a later recheck is scheduled on the brain, not waited for. Install or update the
  operator copy from the repo on BOTH operator machines (the ops VM and the Mac) after every merge that changes it:
  `install -m 755 goldbot/ops/linux/goldbot-deploy-all.sh ~/bin/goldbot-deploy-all`, then check that
  `shasum -a 256 ~/bin/goldbot-deploy-all` (the Mac; `sha256sum` on the VM) equals the merged file's
  (`git show origin/main:goldbot/ops/linux/goldbot-deploy-all.sh | shasum -a 256`), and record both in the deploy note.
* **Rule 4 in every deploy log.** About 10 minutes after the brain's record, goldbot-deploy-all runs
  `python -m goldbot.ops.deploy_check --since <deploy start>` on the brain and prints one block per account: bridge,
  pass, decisions, entry, positions, each ok / wait / fail, and PASS / PENDING / FAIL. Decisions count only at an
  *expected* 15m close: the market open from 90 min before it to 60 min after it (settings `deploy_check`; on Friday
  the market counts as closed from the gold friday_cut, 19:30 UTC in winter). The gold-only engines journal nothing
  from about an hour before the daily break until 23:30-00:15 UTC after the reopen, and miss up to 4 open-market
  closes in a row when they have nothing to record (SRE 12-01..12-08), so decisions FAIL only after 5 expected closes
  in a row without a part. A gap there, fewer than 5 such closes, or a closed market is PENDING, with the close it is
  judged at: after a 21:40 UTC winter deploy, the 5th expected close from 00:45 UTC (01:45, re-check after 01:47).
  The run checks again at that time when it is within 30 min (`GOLDBOT_RULE4_RECHECK_MAX_S`); later, it schedules
  the check on the brain as a one-shot timer (`goldbot-rule4-<deploy start>`, as the goldbot user, hardened as
  goldbot-run-job@, removed when done) that sends a PENDING or FAIL result to Telegram with the rollback for what the
  run changed, and ends with `rule 4: PENDING until <time> UTC: scheduled on the brain ...` and exit 3. The timer is
  lost if the brain reboots before then: `systemctl list-timers 'goldbot-rule4-*'` on the brain shows it; if it is
  gone, run the printed command yourself. If it could not be scheduled: `NOT scheduled ... Check again then with:
  ssh ... deploy_check --since <deploy start>`, which you run at that time, and exit 1. Exit codes of the run: 0
  deployed and rule 4 PASS; 3 rule 4 PENDING with the recheck scheduled and nothing else wrong; 1 anything else (a
  host failed or timed out, rule 4 FAIL or NOT CHECKED, a PENDING not scheduled). Nothing is wrong yet on 3. A long open-market silence (vantage-demo ~20 closes on
  2026-12-02) still FAILs a deploy that falls in it: a known limit until finding DECISIONS-FRESHNESS lands. FAIL ends
  the run with `rule 4: NOT MET` and the rollback for what the run changed: the brain's (`sudo goldbot-deploy
  --rollback <previous sha>` on the brain) only when the brain reported `deployed`; the MT5 boxes' (the same command
  on each box whose checkout moved to the target, a timed-out one included) when the brain was held, not in the run
  or `already running`; both when unsure (the brain timed out or failed, or `already running` while engines restarted
  after the deploy started: the Telegram approval timer applied the same commit). Check that trading resumed on
  that account. Run it by hand any time, on the brain:
  `sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.deploy_check --since $(( $(date +%s) - 900 ))'`.
* **A deploy's own alerts are held (ADR 0094).** While `state/deploy_window.json` (written by goldbot-deploy on the
  brain, from the switch to 20 min after the record) or `state/deploy_window_manual.json` (opened on the brain with
  `sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.deploy_window open --minutes 30'`; at most 30, re-run to extend)
  is open, new `tick_errors:` and `bridge_compat:` alerts are held. One still bad after the window is told on the next
  poll. `bridge:`, `engine_loop:`, `heartbeat:` and every other check alert as before. To see whether a window is
  open: `... -m goldbot.ops.deploy_window show`. A window file that cannot be read, or spans more than 2 h, holds
  nothing. To end one early, delete the file (as the goldbot user).
* By hand on either VM: `sudo goldbot-deploy latest` (or a specific commit id). Same checks, same rollback.
  Run it inside `tmux` (`tmux new -s deploy`; after a dropped connection, `tmux attach -t deploy`), or as
  `sudo systemd-run --wait --pty --unit goldbot-deploy-manual /usr/local/sbin/goldbot-deploy <args>`. The script
  ignores a hang-up and keeps going either way,
  but only then do you see its last lines. `/var/lib/goldbot-deploy/deploys.jsonl` (and Telegram) is the record of
  what happened; the end of the terminal output can be lost.
  To stop a deploy during its pre-checks, prefer `sudo systemctl stop goldbot-deploy-manual` (or the unit's name) to
  a Ctrl-C: `timeout` runs each check in its own process group, so a terminal Ctrl-C may not reach it, and the
  temporary copy of settings.local.yaml (`/tmp/goldbot-deploy-*`) can take up to 310 s (300 s check + 10 s kill)
  to be removed. Nothing has moved or restarted at that point (security I2).
  On Ubuntu 26.04 `timeout` is uutils', whose kill reaches only the check itself, not processes it started; the
  deploy uses GNU's `gnutimeout` (package `gnu-coreutils`) when present, and never waits on a leftover process
  either way (CI #591). Check with `command -v gnutimeout` after a rebuild on 26.04.
* **A deploy planned for later is recorded on the brain, always** (DEPLOY-SLOT-MISSED). Nothing else can notice that it
  did not run. Right after planning it: "Planned deploy missed" in section 6 has the command.
* **What ran before runs after (incident 2026-10-20).** Before it stops anything, goldbot-deploy records the units
  that are active. One unit that fails to start never keeps the others down. A rollback starts only those units, and
  after any rollback (successful or not) starts each of them again that is not active; the record (and Telegram) ends
  with `running: ...; not running: ...`. A unit that was not active before (for example a newly enabled
  `goldbot-engine@<account>`) is not started by a rollback. Such a new engine is started last, without waiting, and
  judged on its own: if it is down because its bridge is not ok (`bridge:`, `terminal:` or `bridge_compat:<account>`
  in `goldbot run health`), the deploy stays and reports *deployed_degraded* with `engine@<account> blocked by its
  bridge (<check>)`: log that MT5 box in (section 0.3b), then `sudo systemctl restart goldbot-engine@<account>`. If
  its bridge is ok, the deploy rolls back (its journal says why: `journalctl -u goldbot-engine@<account> -n 100`). An
  engine that was running before and is not after still rolls the deploy back. If a record says `failed` with
  `not running: <units>`: `systemctl status <unit>` and `journalctl -u <unit> -n 100` for each, fix the cause, then
  `sudo systemctl start <unit>`; check `goldbot run health` is back to its pre-deploy state.
* **Before going back to a release from before 2026-12-31, end the drills and approvals on the brain.** That release takes a drill
  or an approved version for a deploy somebody planned, and would tell it on Telegram and issue #34 as a fault.
  `sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.deploy_slot show'`: if a line starts with
  `drill:` or `approved:`, run the same with `cancel <host>` instead of `show`. It ends every plan of the host, so record a
  real one (a line with the host alone) again afterwards.
* **Going back by hand:** `sudo goldbot-deploy --rollback <older commit id>`. It accepts only an older commit of the
  one that runs, on `main`, that passed CI or ran on this box before (`/var/lib/goldbot-deploy/deploys.jsonl`). Same
  lock, same wait for a pending entry, same restart order and 90 s check. If the rollback is unstable, the version
  that ran before is restored. Telegram reports *rolled_back_manual* (or *rollback_reverted*); the `deploy` health
  check warns until the next deploy. A pending Telegram deploy approval is cancelled by the rollback. Telegram offers
  the newer version again: tap **Skip** until the fix is merged. After a rollback the health check
  `schema_skew:<account>` may warn: the older engine is reading state the newer one wrote and ignoring its new
  fields (it names the files). That is expected after a rollback. If it **fails**, an approve/reject click was
  dropped because the older release could not read it; that proposal expired unapplied. Roll forward (or approve
  again on the next card). The failure turns into a warning an hour after the refusal (the warning keeps its time);
  another refused click fails and alerts again. The counts live in the running engine: a restart clears them, but
  the engine rewrites `engine_<account>.json` only on a tick or a bar, so health keeps showing the old block until
  the first tick after the restart (over a weekend: the Sunday open). Every other service (supervisor, scheduler,
  telegram, news, api) reports the same way as `schema_skew:svc:<service>` (from `heartbeat_<service>.json`,
  refreshed every minute, so a restart clears it within a minute). `schema_skew:svc:telegram` matters most: the
  Telegram service carries the owner's decisions. A scheduler warning means the older release is ignoring a newer
  job-control field in `aux.db` (for example a pause): check `job:<name>` and roll forward before the job's next
  slot if that field matters. A heartbeat from a release before this check carries no block and is skipped. "block unreadable: the
  process could not build it" means the summary itself failed in that service (a bug, traceback once in its log):
  the skew of that process is unknown until it is fixed; file an issue and restart the service.
* **After a rollback below `04f6266`, once you have rolled forward again: remove the decider identities.** A
  release older than `04f6266` (BACKLOG 52) writes who decided into every proposal it archives in
  `approvals/done/*.json`: `decided_by` (a Telegram user id) and `decided_via` (`telegram:<id>` or
  `dashboard:<email>`). It also writes them into `control.json`. The newer release drops those fields when it reads
  a file and keeps only the channel. It rewrites `control.json` on its next halt, re-arm or mode change, but it never
  rewrites a done file, so the identities stay on disk. List the affected files with
  `sudo -u goldbot grep -rlE '"decided_(by|via)"' --include='*.json' /opt/goldbot/state/approvals/done`. If any are
  listed, scrub them in place with the block below. It is safe while the services run. It removes only the two
  fields and keeps the channel, the outcome, `decided_ts` and the file's modification time, which the dashboard's
  recent list and the daily digest read. Run the `grep` again: no output means you are done. **Do not delete done
  files to get rid of the identities.** They are more than history: the auto-mode evidence (decided proposals and
  their outcomes), the daily digest and the performance report all count them. The audit log (the audit table in
  `aux.db`) holds dashboard decisions with the user's email in every release. It holds Telegram decisions only
  from `3817db7`. So a Telegram decision made while the older release ran has no audit row, and after the scrub it
  is recorded only as "via Telegram". That is acceptable because only the allow-listed owner ids can decide on
  Telegram.

  ```bash
  sudo -u goldbot /opt/goldbot/.venv/bin/python - <<'PY'
  import json, os
  from pathlib import Path
  from goldbot.base import load_record_json, write_atomic
  from goldbot.telegram.approvals import Proposal
  for f in sorted(Path("/opt/goldbot/state/approvals/done").glob("*.json")):
      text = f.read_text()
      d = json.loads(text)
      if not {"decided_by", "decided_via"} & d.keys():
          continue
      st = f.stat()
      d["decided_channel"] = load_record_json(Proposal, text, source="approvals/done").decided_channel
      d.pop("decided_by", None)
      d.pop("decided_via", None)
      write_atomic(f, json.dumps(d))
      os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
      print("scrubbed", f.name)
  PY
  ```
* **After a rollback below `e98eec8`, once you have rolled forward again: reset the classifier's `last_known`.**
  From `e98eec8` the account classifier keeps `last_known` in `state/classifier_<account>.json`: the last Raw or
  Standard class it stored. A stored *unknown* adopts Raw on a single Friday run only when `last_known` is not
  Standard. An older release (the Friday `nightly_costs` re-run) keeps the field when it rewrites the file but never
  updates it, so if it stored Standard while it ran, `last_known` can still say Raw. Back on the newer release, the
  first Friday that stores Raw or Standard corrects it; until then, a stored unknown could be relaxed to Raw on one
  run instead of two. To close that gap, remove the field: the newer release then re-derives it on its next read
  (the stored class when it is Raw or Standard; for a stored unknown, Standard if any kept run was Standard).
  Nothing else in the file changes. Do not run it during Friday's 23:10 `nightly_costs` job.

  ```bash
  sudo -u goldbot /opt/goldbot/.venv/bin/python - <<'PY'
  import json
  from pathlib import Path
  from goldbot.base import write_atomic
  for f in sorted(Path("/opt/goldbot/state").glob("classifier_*.json")):
      d = json.loads(f.read_text())
      if "last_known" in d:
          del d["last_known"]
          write_atomic(f, json.dumps(d, default=str))
          print("reset", f.name)
  PY
  ```

  Doing nothing is also acceptable: the gap closes at the next Friday that stores a known class.
* Before anything is touched, every deploy and rollback also checks:
  * **aux.db.** A target from before schema compatibility (no `compat_back_to` in its `goldbot/db/migrations.py`)
    cannot open aux.db at schema 5. The script stops every service (inputs, supervisor, engines last), steps aux.db
    back 5 -> 4 as the service user with every row kept, then starts them (supervisor first). Any other version the
    target does not know is refused, with nothing changed. The next forward deploy re-applies 5.
  * **settings.local.yaml.** It is validated with the target's own `Settings`. A key the target does not know (for
    example `risk.min_lot_risk_cap` on code from before the October batch) would stop every service, so the deploy
    is refused and the message names the keys, never their values. Edit the file, or add
    `--drop-unknown-local-keys`: unknown keys are moved aside and the original is kept as
    `config/settings.local.yaml.<UTC time>.bak`. Put them back after the next forward deploy. An invalid value is
    never dropped. A `risk_day_anchor` or `feature_day_anchor` other than the fixed day is invalid:
    see "Settings refuse to load: a day anchor" in section 6.
  * **Scheduler jobs.** While a job runs, a manual deploy is refused and a Telegram approval waits. The scheduler is
    stopped first and checked again (a job counts as running while its lock is held, or when the running release
    takes no locks yet; a record with a free lock is stale and named). `--interrupt-jobs` deploys anyway (that job's slot is not re-run) and stops
    every running `goldbot-run-job@*` first, saying which.
  * Only `enabled` units are restarted, so a stray, disabled engine instance is never started. Oneshot units
    (`goldbot-run-job@*` is not listed at all; chart-fetch, chart-capture) are stopped for the switch and never
    restarted: their timers start them.
* **Rollback floor.** `/etc/goldbot/rollback-floor` (optional, root-owned, one commit id): `--rollback` refuses any
  commit older than it. Set it after a deploy that must never be undone (for example the auth hardening,
  docs/deploy/2026-10-batch.md 8.1). Removing it is your decision. Both the box's git copy and GitHub (compare API)
  must confirm that the target descends from the floor. When GitHub cannot confirm (offline, rate limit), the
  rollback is refused with "GitHub can't confirm the floor"; to go ahead anyway, remove the floor deliberately
  (`sudo rm /etc/goldbot/rollback-floor`), roll back, and set it again.
  **Recommended:** once the release with ADR 0010 ("persisted state is read tolerantly") is deployed and healthy,
  set the floor to its commit. From that release on, an older version reads files a newer one wrote and ignores
  fields it does not know. A version from before it rejects them: it can skip closed trades, hide pending
  proposals, or fail to start the scheduler, shadow book or registry. You decide whether to set the floor.
* **Health compared with a baseline (brain).** Before the switch the script saves `goldbot run health --out
  logs/health_before_deploy.json` (as goldbot). After the 90 s check it runs it again (`logs/health_after_deploy.json`)
  and compares. If a check got worse (ok -> warn, warn -> fail, or a new warn/fail), the result is
  `deployed_degraded` with the check names, also on Telegram, and the `deploy` health check warns. There is no
  automatic rollback for this: exits keep running, and you decide (`goldbot run health`, then `--rollback` if needed).
  Checks that need the market open look the same before and after when it is closed.
* The health check `deploy` shows the last result.
* **goldbot-deploy installs Python packages from `uv.lock`** (`uv sync --frozen`, when `pyproject.toml` or
  `uv.lock` changes) from the release that brings that change. A box bootstrapped at or after that release already
  has it. An older box keeps the old root copy (`uv pip install`, unpinned) until you reinstall it with the
  hash-checked steps below. Do that before its next deploy.
* **Installing a new goldbot-deploy** (when a release changes `goldbot/ops/linux/goldbot-deploy.sh`, after the
  security reviewer signed it off). Root runs it, so root never takes it from `/opt/goldbot`:

  1. **On your Mac** (your own clone, not the box): check the commit is on GitHub's `main`, then note the script's hash at the
     commit you deploy.
     ```bash
     git -C <your goldbot clone> fetch -q origin && git -C <your goldbot clone> show <SHA>:goldbot/ops/linux/goldbot-deploy.sh | shasum -a 256
     git -C <your goldbot clone> merge-base --is-ancestor <SHA> origin/main && echo on-main
     ```
     Without `on-main` (or if `git show` says the commit is unknown), stop.
  2. **On the box**, root downloads that commit's copy from GitHub into a root-only folder, checks it against the
     hash from step 1, and installs it only if they match (`sha256sum -c` prints `OK`, otherwise nothing is installed):
     ```bash
     sudo install -d -m 700 -o root -g root /root/goldbot-deploy-new
     sudo curl -fsSL -o /root/goldbot-deploy-new/goldbot-deploy https://raw.githubusercontent.com/engraamirkhan/goldbot/<SHA>/goldbot/ops/linux/goldbot-deploy.sh
     echo "<HASH FROM STEP 1>  /root/goldbot-deploy-new/goldbot-deploy" | sudo sha256sum -c - \
       && sudo install -m 755 -o root -g root /root/goldbot-deploy-new/goldbot-deploy /usr/local/sbin/goldbot-deploy
     sudo rm -rf /root/goldbot-deploy-new
     ```
     Never install it from `/opt/goldbot` or from `sudo -u goldbot git show`. The service user can write that tree and
     its `.git` (`git replace` can swap the file), so a hash computed there proves nothing.
* **Release (Mac): `scripts/release.sh [--hotfix] "<PR title>" <body-file>`** from the lane's own branch. It refuses a PR
  under 50 changed lines unless `--hotfix` (money path only), appends a timing record to `~/tmp/release/timings.jsonl`, merges
  origin/main, runs ruff + mypy, pushes, opens the PR with auto-merge, stages the commit on the brain, runs
  `scripts/ci_local.sh` beside GitHub's checks (GitHub is the gate), deploys the merge commit as soon as it merges
  (its tree is the tested PR head's, which the brain's CI check verifies itself), and checks the deploy record and
  the engine. Logs in `~/tmp/release/`.
* **Fast deploy (staging, adaptive window, watcher).** `sudo goldbot-deploy --stage <sha>` (run by `scripts/release.sh`
  right after the push, over SSH) pre-builds a commit under `/opt/goldbot-stage/<sha>` as the service user in a
  512 MB cgroup (`MemoryMax`; an out-of-memory kill ends the build, never the engine): it warms the uv cache and
  builds `web/dist`, with a manifest. It touches no service, is idempotent, refuses a non-sha, a non-brain box and a
  commit that is not a fast-forward of what runs, and the two newest stages are kept. The deploy reuses a stage only
  when its web tree equals the target's and the files hash to the manifest, else it builds as before (`staging
  failed` is harmless). Measured 2026-10-19 (b5b6c107): stable with fresh heartbeats after 34 s, engine down 3 s
  (was about 2 min 20 s with the fixed 90 s window).
  Health passes once every daemon has been active and un-restarted for 30 s, each service with a heartbeat
  (supervisor, scheduler, telegram, news, api) has written a fresh one since its restart and
  `supervisor.json` is new (engines are judged by "active, not restarted", they write only on ticks). A restart in
  the first 90 s rolls back: before the report at once, after it by `goldbot-deploy-watch-*` (check
  `journalctl -u 'goldbot-deploy-watch-*'` and the last line of `deploys.jsonl` 90 s after a deploy). A manual
  rollback and the recovery after a failed deploy still wait the full 90 s. Restart order: supervisor, engines, the
  rest. Failure modes: stage dir full (`rm -rf /opt/goldbot-stage/*` as the service user, then `git worktree prune`),
  watcher missing (`systemd-run` failed: the health checks still alert within 6 minutes). First use needs the new
  root script installed with the hash-checked steps above.
* **If a deploy says `refused`:** the detail says why and nothing was changed. **If it says `failed`:** the rollback
  did not recover every service. Run `journalctl -u 'goldbot-*' -n 200` and `goldbot run health`, then start the
  units by hand (supervisor first). For aux.db errors, see docs/deploy/2026-10-batch.md 5.1.

#### Attended MT5 box upgrade (Sat 24 Oct, 10:00 UK, owner on VNC)

One checked script, `goldbot/ops/linux/mt5-box-upgrade.sh`, runs the plan in three phases and prints a PASS/FAIL
table of states only (never Config/ contents, a login, a host or a token). Each phase can be run again. It refuses
unless the market is closed (Friday from 22:30 UTC, Saturday, Sunday until 21:00 UTC), no engine unit is active on the
box, and you attest the book is flat and the engine is stopped (the box cannot see the brain's engine or the
account's positions itself). Run every step inside `tmux new -s upgrade`. `<SHA>` is the approved commit on `main`
and `<HASH>` the script's hash (step 2); both go in the deploy note. Root runs the script, so it never runs from
`/opt/goldbot`, which the mt5 user can write.

1. **Brain: stop the engine and check the book is flat.** `is-active` must print `inactive`, and the dashboard (or
   Telegram) must show no open positions. If a position is open, stop here; do not close it by hand to make the test possible.
   ```bash
   sudo systemctl stop goldbot-engine@icm-demo && systemctl is-active goldbot-engine@icm-demo
   ```
2. **Mac: check the commit and note the script's hash.** Without `on-main`, stop.
   ```bash
   git -C <your goldbot clone> fetch -q origin && git -C <your goldbot clone> merge-base --is-ancestor <SHA> origin/main && echo on-main && git -C <your goldbot clone> show <SHA>:goldbot/ops/linux/mt5-box-upgrade.sh | shasum -a 256
   ```
3. **MT5 box: download it into a root-only folder and check the hash** (`sha256sum -c` must print `OK`).
   ```bash
   sudo install -d -m 700 -o root -g root /root/mt5-upgrade && sudo curl -fsSL -o /root/mt5-upgrade/mt5-box-upgrade https://raw.githubusercontent.com/engraamirkhan/goldbot/<SHA>/goldbot/ops/linux/mt5-box-upgrade.sh && echo "<HASH>  /root/mt5-upgrade/mt5-box-upgrade" | sudo sha256sum -c - && sudo chmod 700 /root/mt5-upgrade/mt5-box-upgrade
   ```
4. **Precheck** (plan step 1: market closed, book flat, engine stopped, `Config/` backed up). All rows must be PASS.
   ```bash
   sudo /root/mt5-upgrade/mt5-box-upgrade precheck <SHA> --book-flat --engine-stopped
   ```
5. **Install** (plan steps 2 to 5): `goldbot-deploy <SHA>`, then the four units, the watchdog/probe scripts and the
   terminal unit's AutoTrading script (`/usr/local/libexec/goldbot/mt5-experts-enable.sh`, 0.3b B4) from
   root's own clone at exactly `<SHA>`, then it stops the transient `goldbot-mt5-terminal-check`, kills the stray
   terminal, enables `goldbot-mt5-terminal@icm-demo` and leaves the watchdog timer **off**. It records the previous
   commit in `/var/lib/goldbot-mt5-upgrade/previous-sha` (root-only) and the boot id. The last row says `run: sudo reboot`.
   ```bash
   sudo /root/mt5-upgrade/mt5-box-upgrade install <SHA> --book-flat --engine-stopped
   ```
6. **Cold restart** (plan step 6). Have the VNC tunnel ready (0.3) and note the time. Wait 3 minutes, then log in again.
   ```bash
   sudo reboot
   ```
7. **Post-reboot** (plan steps 7 and 8). It checks that the machine really rebooted, that xvfb, the terminal and the
   bridge are active, that exactly one `terminal64.exe` runs, that `/health` is `ok` and that the bridge's restart
   count stays steady for 30 s. Only if every row passes does it enable `goldbot-bridge-watchdog@icm-demo.timer` and
   write the rollback floor (`/etc/goldbot/rollback-floor`) = `<SHA>`. A floor that already holds another commit is
   never overwritten (the row FAILs; change it deliberately).
   ```bash
   sudo /root/mt5-upgrade/mt5-box-upgrade post-reboot <SHA>
   ```
   The pass criteria of "Cold-restart test of the saved login" still apply on top: within 10 min of the reboot, on the
   brain `bridge:icm-demo` and `terminal:icm-demo` are ok, and Telegram showed the down alert within 6 min and then
   the recovery. Its steps 4 to 6 (kill test, wineserver owner, hardening check, write-up) follow.
8. **Clean up and resume.** Delete the download and, once you no longer need it, the `Config/` copy; then start the
   engine on the brain. Record unit states and times in the deploy note (no login, server name or host).
   ```bash
   sudo rm -rf /root/mt5-upgrade && sudo -u mt5 -H rm -rf /home/mt5/config-backup
   ```
   ```bash
   sudo systemctl start goldbot-engine@icm-demo
   ```

**If the cold-restart test fails** (any FAIL row in step 7, or no pass within 10 min). The script has changed nothing
more: the watchdog timer is still off and no floor is set, so a rollback is allowed. The market is closed until Sunday
22:00 UTC and the engine stays stopped, so there is time; do not hurry.
1. Read why, states only: `sudo journalctl -u goldbot-mt5-terminal@icm-demo -u goldbot-bridge@icm-demo -b -n 100 --no-pager`
   and `systemctl status goldbot-mt5-terminal@icm-demo goldbot-bridge@icm-demo --no-pager`.
2. `not_logged_in`: `goldbot-mt5 login icm-demo` (0.3 "Later logins need no VNC"). `wrong_account`, or the command
   fails: log in over VNC (0.3), or restore the `Config/` copy:
   ```bash
   sudo systemctl stop goldbot-mt5-terminal@icm-demo && sudo -u mt5 -H cp -a /home/mt5/config-backup/Config/. /home/mt5/.wine/drive_c/MT5/ICMarkets/Config/ && sudo systemctl start goldbot-mt5-terminal@icm-demo
   ```
   Then run step 7 again (reboot once more first if the test is to be repeated from cold).
3. More than one `terminal64.exe`, or a unit stuck:
   ```bash
   sudo systemctl stop goldbot-bridge@icm-demo goldbot-mt5-terminal@icm-demo && sudo pkill -u mt5 -f 'terminal64[.]exe'; sudo systemctl start goldbot-mt5-terminal@icm-demo
   ```
   then step 7 again.
4. Still failing after 30 minutes, or the terminal cannot be made to log in: go back to the previous version. This
   disables the terminal unit, puts the previous bridge unit back from root's own clone at the recorded commit, rolls
   the code back (accepted because no floor is set) and restarts the bridge, which starts the terminal itself, as before:
   ```bash
   P=$(sudo cat /var/lib/goldbot-mt5-upgrade/previous-sha) && sudo systemctl disable --now goldbot-mt5-terminal@icm-demo && sudo env P=$P bash -c 'set -e; [ ${#P} = 40 ]; d=$(mktemp -d /root/goldbot-ops.XXXXXX); trap "rm -rf -- $d" EXIT; git clone -q --filter=blob:none --no-checkout https://github.com/engraamirkhan/goldbot.git $d/r; git -C $d/r merge-base --is-ancestor $P origin/main; git -C $d/r checkout -q --detach $P; install -m 644 -o root -g root $d/r/goldbot/ops/linux/systemd/goldbot-bridge@.service /etc/systemd/system/; systemctl daemon-reload' && sudo goldbot-deploy --rollback $P && sudo systemctl restart goldbot-bridge@icm-demo
   ```
   Then `systemctl is-active goldbot-bridge@icm-demo`, `curl -s 127.0.0.1:8765/health` and, on the brain, preflight.
   Keep the engine stopped until `/health` shows `"terminal": "ok"`. Open a postmortem in `docs/incidents/` and
   tell the program director within 24 h what failed and the new date.

#### dp-v1 artifacts: install, PRC, pin, rollback (brain)
The deep-policy encoder `seq1-emb-v2` and its PCA are fitted on the Mac (`scripts/research/train_seq1_emb_v2.py
--record`, output in `~/tmp/seq1-emb-v2/fold-<fold>/`) and are never committed (ADR 0048). The brain serves them with
numpy only (ADR 0113 C2). `goldbot/ops/dp_artifacts.py` moves them; nothing runs as root, every brain step runs as the
`goldbot` user through the `goldbot` wrapper, and the brain is reached only through the alias in
`~/.ssh/goldbot.conf`. Installing never pins and never restarts anything. The brain must already run a release
that contains `goldbot/ops/dp_artifacts.py`. `<sha>` below is the served encoder's sha256, which is the
`encoder_sha256` in the fold's `pca.json` (`jq -r .encoder_sha256 ~/tmp/seq1-emb-v2/fold-v0/pca.json`).

1. Install (on the Mac, in the repo). This builds the bundle and refuses a sha that is not in the fold's
   `manifest.json` or has no PCA of its own. It streams each file to `state/inbox/dp-v1/<sha>/` on the brain. There it
   reads each file once into a private staging directory, checks every sha256 and loads the pair from that copy, moves
   the copy to `models/dp-v1/<sha>/` in one rename, writes `models/manifests/dp-v1-<sha>.json` and clears the inbox.
   It is safe to run again: identical files are left alone. A different file at the same path refuses the whole step,
   and so does a failure partway through; in both cases no new file is left behind. A leftover
   `models/dp-v1/<sha>/` without every bundle file is refused: move it aside, then install again.
   ```bash
   uv run python -m goldbot.ops.dp_artifacts install ~/tmp/seq1-emb-v2/fold-v0 --sha <sha>
   ```
2. PRC on the brain (aarch64 parity against the committed fixture and against the bundle's reference outputs, p50/p95
   latency, RSS, load and restart time). It writes `models/dp-v1/<sha>/prc.json` and exits 1 when parity fails:
   ```bash
   ssh -F ~/.ssh/goldbot.conf goldbot-brain 'cd /opt/goldbot && sudo -n -u goldbot .venv/bin/python scripts/ops/dp_prc.py --models /opt/goldbot/models --sha <sha>'
   ```
   Put the `latency_ms` and `rss_mb` figures in the deploy note. The budget is p95 under 50 ms a decision and under
   100 MB of RSS added to the engine.
3. Pin. This is refused unless the sha is installed, its files are intact and its PRC passed on this machine with this
   numpy. The pin records the sha256 of that `prc.json`, so after a new PRC (a numpy upgrade, say) pin again to
   accept it:
   ```bash
   ssh -F ~/.ssh/goldbot.conf goldbot-brain goldbot dp_artifacts pin <sha>
   ```
   The engine serves the pinned pair only if it is also approved: `config/models/dp_v1_served.yaml` must list it
   under `approved` (`- {encoder_sha256: <sha>, pca_sha256: <the fold manifest's pca_sha256>}`), added in a
   reviewed commit and deployed. `goldbot/engine/dp_serve.py` re-checks approval, pin, files and PRC every time it
   loads, at engine start. Anything missing means DP is off, and the engine logs the reason
   (`dp-v1 trunk not served (...)`). Never restart the engine inside the deploy watcher's 90 s window.
4. Check: `ssh -F ~/.ssh/goldbot.conf goldbot-brain goldbot dp_artifacts status`, and the health line `dp_serving`
   reads `DP servable: encoder <sha12> ...`.

**Rollback** puts the previous pin back after checking its files again and that its PRC still passes here; otherwise it
is refused and the pin is unchanged (use `unpin`). If there was no previous pin, it removes the pin, so DP is off and V4
serves. Artifacts are never deleted:
```bash
ssh -F ~/.ssh/goldbot.conf goldbot-brain goldbot dp_artifacts rollback
```
To switch DP off at once whatever the history: `ssh -F ~/.ssh/goldbot.conf goldbot-brain goldbot dp_artifacts unpin`.

**When `dp_serving` warns** (DP is off and V4 serves; this is never a FAIL):

| reason | recovery |
| --- | --- |
| `pin unreadable` | `goldbot dp_artifacts unpin`, then pin again (step 3) |
| `not in the approved list` | the pinned pair is not in `config/models/dp_v1_served.yaml`: `rollback`, or ship the yaml change through review and deploy |
| `parity record changed since the pin` | a new PRC was recorded: if it passed, pin again (step 3) |
| `pinned sha <x> missing` | install it again (step 1; idempotent) or `rollback` |
| `bad artifact: ...` / `missing artifact` | a file was edited or lost: restore `models/dp-v1/<sha>/` from the backup (0.6) or `rollback`, then reinstall |
| `parity unmeasured on this host` | run the PRC (step 2) |
| `parity measured on numpy X, now Y` / `on <machine>` | a numpy upgrade or re-host changed the BLAS: run the PRC again (step 2) |
| `parity failed` | `rollback`; do not pin again until the PRC passes. Open a `docs/incidents/` postmortem |

The daily backup copies `models/` (dp-v1 included), and the restore drill checks every `models/dp-v1/*/bundle.json`
file against its sha256.

**When `rl_gap` warns** (the rl-v1 fill gap per (broker, base arm); a WARN, never a FAIL; R201):

| reason | what it means | recovery |
| --- | --- | --- |
| `gap stale for more than 24 h` | the gap of that arm cannot be read, so its `<ARM>RL` rows send nothing (`rl_gate:stale`); the reason names the fill | an RL fill row has a NULL `label_fill_r_v2` (missing commission, fx or swap), no logged propensity or p_none, or a gap row beyond ±10 R (erratum E5, unreconciled): the data-engineer replaces the `exploration_trades` record from the broker's deals; the arm resumes at the next decision. Open a `docs/incidents/` note |
| `RL fills unresolvable` | over 5 % of the arm's RL fills closed 8+ days ago with no replay target | the replay label of those candidates did not resolve: data-engineer checks the r2 replay of the events (`rl_targets` job) |
| `\|gap\| > 0.25 R` / `one fill carries ... half of the weight` (from 5 fills) | monitoring only: the engine still uses the gap (no cap) | read it with the quant reviewer; nothing to switch off |

### 0.6 Backups and restore (brain)
The scheduler backs up the brain's state every day at 22:15 UTC with `restic`. The backup is encrypted on the
brain and sent to **Oracle Object Storage** (free tier, 20 GB). It never goes to GitHub. Each backup holds:

* `core.db` and `aux.db`, copied consistently while the services run;
* the state JSON files;
* the trial registry;
* the models, with their checksums;
* the brain's own Parquet: ticks, fills, trades and the decisions journal.

**Never copy over live state in place.** Restore into an empty folder, stop every goldbot service, then move the files
into `state/`. Copying over `aux.db` with `cp -p` or `rsync -a --inplace` while the API runs can keep the file's inode,
size and timestamps, and the trades ledger's cache (`api/trades_ledger.py`) would then serve the old records until the
API restarts.

**If only `state/backup_last.json` was lost** on a brain that still runs, its backups refuse ("no good backup recorded
here"): run `goldbot run backup --same-brain` once. Never on a rebuilt brain, which restores first.

Bars from releases and secrets are left out. Every Sunday at 10:00 UTC a restore drill restores the latest backup to
a temporary folder and checks it. Health shows `backup_age` (warn after 26 h, fail after 72 h; Telegram tells you
at the first warning; it also warns when a backup took 10 min or more, because restic cancels a backup near 20 min
under the brain's no-delete key, ADR 0002), `restore_drill` (fail when the drill fails) and `backup_prune` (warn when the monthly
retention run from your Mac is older than 45 days).

**Object Storage size (`object_storage`).** After each nightly backup (also a failed one) the brain sums every object
version in the bucket, previous versions included, through the bucket's S3-compatible API signed with the restic
keys already in the keyring (no new credential; nothing to install), and writes `state/object_storage_size.json`.
Health warns at 15 GB and fails at 19 GB of the 20 GB free tier (`backup.storage_warn_gb`, `storage_fail_gb`);
Telegram tells you at the first warning. A missing, older-than-48-h or unreadable reading shows "size unknown" as a
warning, never OK (usually the restic keys cannot list the bucket: run `python -m goldbot.ops.storage_size` once, it
prints the size or the error class).
When it warns on size: nothing is lost yet; run the monthly retention from your Mac (`scripts/backup_retention.sh`);
previous versions then leave after the 30-day expiry (ADR 0002), so usage falls about a month later. If it fails,
tell the sre the same day: the next backup could be refused.

**Why two keys.** The brain only adds backups; it never deletes old ones (no `restic forget` or `prune` on the
brain). Old backups are thinned once a month **from your Mac** with a second key. If the brain is ever compromised,
its key cannot wipe the backup history, and the bucket keeps every overwritten or deleted object for 30 more days
(versioning), so even a deleting key cannot remove history at once. Decision record:
`docs/decisions/0002-backup-scope-and-thresholds.md`.

**One-time setup, in the Oracle Cloud console (browser):**
1. *Storage -> Object Storage -> Buckets -> Create bucket*: name `goldbot-backup`, Standard tier, private (the
   default). Note the **namespace** (shown on the bucket page) and your **region identifier** (e.g.
   `eu-frankfurt-1`, top right -> region -> manage regions).
2. On the bucket page: *Edit* next to **Object Versioning** -> *Enable*. Then *Lifecycle Policy Rules -> Create
   rule*: name `expire-old-versions`, target **Previous object versions**, action **Delete**, after **30 days**
   (more is fine; never less), enabled. Deleted or overwritten backup files stay recoverable for those 30 days.
   Lifecycle rules only run when Object Storage itself may act on the bucket. Add this service policy once (in
   *Identity -> Policies*, in the root compartment):
   `Allow service objectstorage-<region> to manage object-family in tenancy where target.bucket.name='goldbot-backup'`.
   Use your region identifier, for example `objectstorage-eu-frankfurt-1`.
3. Two users, two groups, two keys (*Identity -> Domains -> Default -> Users / Groups*):
   * **Brain writer** (user and group `goldbot-backup-writer`): add and read objects, no delete. Policy:
     `Allow group goldbot-backup-writer to read buckets in tenancy where target.bucket.name='goldbot-backup'` and
     `Allow group goldbot-backup-writer to manage objects in tenancy where all {target.bucket.name='goldbot-backup', request.permission!='OBJECT_DELETE'}`.
     restic also tries to remove its own lock files. With no delete right those removals fail, so every backup
     leaves a lock behind (restic prints `error in cleanup handler: ... 403`, and the backup still succeeds). The
     brain's read-only commands (restore, drill, `check`) therefore run with `--no-lock` and are never blocked by
     those locks. Your Mac's monthly run clears them (ADR 0002 update 2026-10-16). The no-delete condition is **mandatory**: in
     Oracle the same delete right also removes old versions, so versioning alone does not protect backups from a
     compromised server. If the first `goldbot run backup` below fails on a permission error, stop and ask; the
     fix is an append-only backup target (restic rest-server), never dropping the condition.
   * **Retention** (user and group `goldbot-backup-retention`): full object rights on the bucket, used only from
     your Mac: `Allow group goldbot-backup-retention to manage objects in tenancy where target.bucket.name='goldbot-backup'`.
   On each user: *Customer secret keys -> Generate secret key* (`goldbot-restic-brain`, `goldbot-restic-retention`).
   Copy each **secret** (shown only once) and **access key**. The brain gets only the writer key.
4. In your password manager, generate a long random **restic password** and save it there *first*. Without it no
   backup can ever be restored, and the brain is the only other place that holds it.

**What was set up on 16 Oct 2026 (by the program director, with the OCI CLI from the Mac).** These are the same
objects as steps 1-3, created on the command line. No identifiers are recorded here: the namespace, OCIDs and email
addresses stay in the Oracle console.
* The bucket `goldbot-backup` (Standard tier, private), with Object Versioning enabled.
* A lifecycle rule that deletes **previous object versions** after 30 days, and the `objectstorage-<region>`
  service policy that lets that rule run (step 2).
* Two identity-domain users, `goldbot-backup-writer` and `goldbot-backup-retention`. Identity-domain users must
  have an email address, so each got a plus-addressed form of the owner's email. Nothing is sent to them, and they
  have no console password.
* Two groups of the same names, one user in each.
* One policy, `goldbot-backup-access`, holding the step 3 statements: the writer group may read the bucket and
  manage its objects with the condition `request.permission!='OBJECT_DELETE'`; the retention group may manage
  objects.
* A customer secret key for the **writer** only, stored on the brain as `restic-s3-access-key` /
  `restic-s3-secret-key`. The **retention key is not created yet**. Make it when you set up the monthly retention
  on your Mac (below): on the `goldbot-backup-retention` user, *Customer secret keys -> Generate secret key*, then
  put the two values straight into your Mac's Keychain.

*A new policy takes several minutes to apply.* Until it has, the writer key gets `403 Forbidden`. On 16 Oct the
first `goldbot run backup --init` failed with a 403 on a HEAD request for an object that did not exist yet (restic
checking that no repository is there). Wait 5-10 minutes and run it again. Do not loosen the policy: the same
command succeeded unchanged once the policy had propagated.

**On the brain**: `goldbot run setup` (step 8) asks for the namespace, region, bucket, password and the writer key,
and stores the four `restic-*` keys; then run the last four commands below. **On a brain that replaces a lost one, run
none of those four: restore first** (next part). By hand instead (each command asks for
its value; nothing is echoed):
```bash
goldbot accounts set restic-repository     # s3:https://<namespace>.compat.objectstorage.<region>.oraclecloud.com/goldbot-backup/goldbot
goldbot accounts set restic-password       # the password from your password manager
goldbot accounts set restic-s3-access-key  # the BRAIN WRITER key: access key
goldbot accounts set restic-s3-secret-key  # the BRAIN WRITER key: secret
goldbot run backup --init                  # creates the encrypted repository (once)
goldbot run backup                         # first backup now; prints the snapshot id and size
goldbot run restore-drill                  # restores it to a temp folder and verifies it
goldbot run health                         # backup_age and restore_drill: OK
```

**Restore after losing the brain** (target: running again within 1 hour, not proven: see "Rebuild drill" for what was
rehearsed. Positions keep their broker-side stops meanwhile, and the engines reconcile with the broker on start). Do the
steps in order, on the new brain unless a step says Mac. Steps marked *(not rehearsed)* have never been run.

0. **Make sure the old brain cannot come back** *(not rehearsed)*. Stop its instance in the Oracle console and
   confirm the console shows it Stopped (removing its key later does not close a tunnel already open). Two brains
   on one account would both trade it. If it was lost to a compromise, restore a snapshot from before it
   (`--snapshot <id>` instead of `--latest` in step 2) and give every secret a new value in step 1, at its source: the
   bridge tokens, the MT5 passwords, the Telegram bot token, the restic writer key (delete the old one), the dashboard
   tunnel token, the dead man's URL and every other key `goldbot accounts` holds; then change the dashboard password
   and authenticator.
1. Build a new brain (0.2, then the first block of 0.4), but **do not run "Start everything"** and **make no backup before
   step 5** (a backup of the empty brain would be the newest one, and step 2 would fetch it; `goldbot run backup` now
   refuses).
   * *(not rehearsed)* On the Mac, point the `goldbot-brain` alias in `~/.ssh/goldbot.conf` at the new host: `HostName`
     its public IP, `User ubuntu`, `IdentityFile` the key whose `.pub` you pasted when creating it. Check the host key
     fingerprint on the first connect. The deploy and bar scripts follow that alias.
   * As soon as the bootstrap ends, keep a reboot from starting anything that trades or speaks:
     `sudo systemctl disable goldbot-engine@icm-demo goldbot-scheduler goldbot-telegram`
   * *(not rehearsed)* Only if an MT5 box still runs: before the new brain's key goes on it, remove the old brain's
     tunnel and drift keys there. The second command must print `none left`:
     ```bash
     sudo -u mt5 -H sh -c 'sed -i -e "\|command=\"/bin/false\"|d" -e "\|goldbot-drift-report|d" ~/.ssh/authorized_keys'
     sudo -u mt5 -H sh -c 'grep goldbot ~/.ssh/authorized_keys || echo none left'
     ```
   * Enter the secrets with `goldbot run setup`: they are never in the backup. With no MT5 box, press Enter through
     steps 1 and 2. Every value comes from its source:

     | Wizard step | Value | Source |
     | --- | --- | --- |
     | 3, 4, 5 | Telegram bot token, your Telegram id, your email | @BotFather `/mybots` -> the bot -> API Token; @userinfobot; your own address |
     | 7 | `github-token` | a new fine-grained token (permissions in 0.4); GitHub never shows the old one again |
     | 8 | namespace, region, bucket | Oracle console, the bucket page |
     | 8 | `restic-password` | **your password manager. Without it no backup can be opened, and nothing can replace it** |
     | 8 | `restic-s3-access-key`, `restic-s3-secret-key` | Oracle console: user `goldbot-backup-writer` -> *Customer secret keys* -> generate one. The old secret is not shown again. A user can hold two keys: delete the OLD key once the new one works |
     | 9 | `deadman-url` | healthchecks.io -> the check -> its ping URL |

     The MT5 bridge token is not in the list: it existed on the lost brain and on its box only. With both gone there is no
     value to enter; health needs none while the account reads `reclaimed:<account>`. A new box prints a new one (0.3).
2. Restore and verify (about 3 minutes for 3.5 GB):
   ```bash
   goldbot run restore --latest --to /var/lib/goldbot/restore
   ```
   The folder must be empty or missing; a restore never writes over live state. It prints the snapshot's time, files and
   size, then `verified`. **Check them**: the time is the old brain's last 22:15 UTC run, the size about 3.5 GB and 9,700
   files (December 2026). If it is too new or too small, or a `PROBLEM` line shows, list the snapshots with
   `goldbot run restore --list`, empty the folder (`sudo -u goldbot rm -rf /var/lib/goldbot/restore`) and restore an older
   one with `--snapshot <id>` instead of `--latest`.
3. Stop everything but the bridge tunnels:
   ```bash
   sudo systemctl stop 'goldbot-engine@*' 'goldbot-run-job@*' goldbot-deploy.timer goldbot-deploy.service goldbot-dukascopy-pull.timer goldbot-dukascopy-pull.service goldbot-scheduler goldbot-api goldbot-telegram goldbot-news goldbot-supervisor
   ```
4. Put the files in place. First check where you are: the name must be the **new** host's, and the list may hold only
   `goldbot-bridge-tunnel` units. Otherwise stop here.
   ```bash
   hostname; systemctl list-units 'goldbot-*' --state=active,activating,reloading,deactivating --plain --no-legend
   ```
   Then move every database file the new brain made aside, before copying. A `-wal` or `-journal` file left next to a
   restored database can replace its content, and `integrity_check` still says ok. Keep the `sh -c`: `state/` is private
   to goldbot, so your own shell cannot expand or read anything in it. The first command must end with `moved to`;
   without that line the `&&` stops the copies: keep it, and paste the block whole.
   ```bash
   sudo -u goldbot sh -c 'set -e; cd /opt/goldbot/state; d=$(mktemp -d /var/lib/goldbot/state-old.XXXXXX)/state; mkdir "$d"; find . -type f "(" -name "*.db" -o -name "*.db-*" ")" -exec cp -a --parents -t "$d" {} \; -delete; test -z "$(find . -type f "(" -name "*.db" -o -name "*.db-*" ")")"; echo "moved to $d"' &&
   sudo -u goldbot cp -a /var/lib/goldbot/restore/data/. /opt/goldbot/data/ &&
   sudo -u goldbot cp -a /var/lib/goldbot/restore/models/. /opt/goldbot/models/ &&
   sudo -u goldbot cp -a /var/lib/goldbot/restore/state/. /opt/goldbot/state/
   ```
   Three `cp` lines must run without an error. If one says `No such file or directory` for a folder the snapshot does not
   have (`sudo ls /var/lib/goldbot/restore`), run the lines after it by hand. `state/`
   goes in last: it brings the record that lets `goldbot run backup` run again.

   Before the API starts, sign every restored dashboard session out: `goldbot run revoke-sessions`.
5. Start in two parts.
   * `sudo systemctl start goldbot-supervisor goldbot-api goldbot-news && sudo systemctl enable --now goldbot-telegram`
   * **Check the halt state and limits before starting engines.** A halt, a kill switch or a limit change made after the
     last backup is not in the restored files, so an engine would trade through it:
     `goldbot run health | grep -E 'owner_halt|risk:|kill_switch|limits_'`. Compare with the last alerts on Telegram. In
     doubt, send `/halt` first and re-arm on the dashboard once you are sure. No `risk:` or `kill_switch` line shows
     for an account whose box is gone.
   * `sudo systemctl enable --now goldbot-scheduler && sudo systemctl start goldbot-deploy.timer goldbot-dukascopy-pull.timer`
   * **Which engines:** `goldbot run health | grep reclaimed:` names the accounts whose MT5 box is gone (all three since
     2026-12-21). Leave their engine and tunnel off: such an engine restarts every 10 s and overwrites the restored
     record of its last positions. *(not rehearsed)* Only for an account whose box runs: its tunnel (0.4, or 0.3b B9),
     then `sudo systemctl enable --now goldbot-engine@<account>`.
   * `goldbot run health`, and compare with the table in "Rebuild drill" below.

   Anything after the last backup (at most a day) is gone: approvals, orders and engine state are rebuilt from the
   broker. Trials recorded since then are still on release `research-v1`.
6. Put back what neither the bootstrap nor the backup holds:
   * *(not rehearsed)* **the Dukascopy bar history** (release `data-v1` is empty, ADR 0048): on the Mac, in the goldbot
     folder that has `raw/`, `scripts/local_bars.sh push`. The next Saturday retrain loads it; until then
     `bars:dukascopy` warns. To load it sooner, see "Weekly Dukascopy pull" in section 6, on a host with more than 2 GB of
     memory (loading 2003-2026 at once was killed at 2 GB; 2024-2026 peaked at 0.6 GB). The Mac's current-year file is only
     as new as its last refresh; the weekly pull rebuilds the rest.
   * `raw/broker_m1`: `goldbot run run-job broker_m1_copy --force-rerun` writes it again from the restored bars. Until
     then `learning:broker_m1_copy` FAILs;
   * *(not rehearsed)* the dashboard address: `sudo systemctl enable --now goldbot-dashboard-tunnel` (2.7); the Telegram service
     sends you the new one. Until then, from the Mac: `ssh -F ~/.ssh/goldbot.conf -L 8787:localhost:8787 goldbot-brain`, then open
     <http://localhost:8787>;
   * `config/settings.local.yaml`: the wizard writes only `auth` and `telegram`; add any other key you had set;
   * for each MT5 box: the drift-check ssh key and its `drift.conf` ("Checkout drift", section 6).
7. Once health is clean, take a first backup, `goldbot run backup`. **Only after it prints a `snapshot` id**, remove the
   unencrypted copies:
   `sudo -u goldbot sh -c 'rm -rf /var/lib/goldbot/restore /var/lib/goldbot/state-old.*'`

#### Rebuild drill
**2026-12-30: every step that needs no owner secret or provider account was run twice, from a bare Ubuntu 24.04 ARM
container to a health report: 1 FAIL as the text and code were, 0 FAIL with the fixes below.** 2 CPUs, 2 to 2.5 GB, on the operator's Mac. The state was made up (1,832 files,
0.39 GB, 3 databases), backed up with throwaway keys to a local restic repository, and its host destroyed. Pass 1 ran the
steps as they were printed at commit `0c1ba6e8`; pass 2 ran the steps above with this change's code
(the `data/` copy by hand, because the made-up state had no `models/`). The copy order in step 4 (`data/`, `models/`, then `state/`) was set after
the drill and has not been rehearsed. No real secret or
state was on it. Telegram, the outside alert, mail and the tunnel service were unreachable, and there was no broker.

| Step | Measured | On a real rebuild |
| --- | --- | --- |
| New host | 4 to 9 s, a container | not measured: create the VM in the console; free A1 capacity is often short |
| Bootstrap | 56 s, 52 s (104 s on 2026-12-27) | downloads vary; 2 CPUs as here |
| Secrets | 2 to 5 s, typed by a script | not measured: a person fetching seven values from five places |
| Step 2, fetch and verify | 3 s | 165 s: the brain's own drill of the real backup, 2026-12-27 (9,710 files, 3.5 GB) |
| Steps 3 and 4, stop and files in place | 2 s | 12 s for 3.2 GB (2026-12-27) |
| Step 5, start and first health report | under 15 s | the same |

So the machine's part is about 5 minutes. **The 1 hour target is still unproven**: the owner's part and the VM were never
timed.

**What health shows after the steps**, and why. Pass 2: 0 fail, 7 warn, 89 ok. Lines marked * need real state and were read
on the live brain, not in the drill.

| Line | Shows | Class |
| --- | --- | --- |
| `secrets` | FAIL until stored | needs `telegram-bot-token` |
| `alerts` | WARN `never ran` | needs the real `telegram-bot-token` and Telegram id; OK a minute after Telegram accepts the token |
| `deadman` | WARN until stored | needs `deadman-url` |
| `object_storage` | WARN `never read` | needs the real `restic-s3-access-key` and `restic-s3-secret-key`; read after the first nightly backup |
| `backup_age` | OK or WARN | shows the old brain's record; OK after step 7's backup, which needs the `restic-*` keys |
| `feedback_loop` *, reports on GitHub | no sync, no post | needs `github-token` |
| `reclaimed:<account>` | OK | needs a live MT5 box to go away |
| `learning:broker_m1_capture` *, `qualification` | WARN | needs a live MT5 box and trades |
| `checkout_drift:mt5:<box>` * | WARN, or absent when the record names the box | needs a live MT5 box and the drift key |
| `bars:dukascopy` * | WARN | needs the Mac's `raw/` files (step 6) |
| `learning:broker_m1_copy` * | FAIL until step 6's `run-job` | the folder is not in the backup |
| `checkout_drift` | WARN if `<SHA>` is not the old brain's last deploy | expected; clears with the next `goldbot-deploy` |
| `host_idle` * | WARN `can't check` for 7 days | needs a week of the provider's host |
| `costs:of_record`, `costs:refresh_due`, `backup_prune`, `findings` | WARN | as on the old brain, not the rebuild's |

**What proves the data came back.** `verified` in step 2 (every checksum, `integrity_check`, schema version and row count
against the backup's manifest) is the proof for the copy in `restore/`. For the files in place, health reads them:
`reclaimed:*` (`health_outages.db` and the engine records), `deploy` (`deploys.jsonl`), `job:*` with the old brain's
`last ran` times (`scheduler.json`), `model_serving` and `feature_versions` (`models/`; `no model registry yet` means it is
missing), `aux_growth` and `learning:*` row counts (`aux.db`; 198 MB on 2026-12-30). `backup_age` and `restore_drill` prove
nothing about this restore: they show records the old brain wrote.

**Found wrong and fixed on 2026-12-30**
* The key block told a rebuilt brain to run `goldbot run backup` before the restore. That stored an empty snapshot as the
  newest, and `restore --latest` then fetched it and said `verified`. A brain with no record of a good backup now refuses
  to back up over old snapshots, an empty snapshot is never verified, and `restore` prints the time, size and file count.
* `--snapshot <id>` had no way to list the ids: `goldbot run restore --list`.
* The steps started the `icm-demo` engine, whose box is gone: it restarted every 10 s and overwrote its restored record.
* `secrets` FAILed for good on a rebuilt brain: it wanted bridge tokens that existed only on the lost machines.
* `broker_m1_copy` crashed while the store had no broker bar, which FAILed `job:broker_m1_copy` and `feedback_loop`.
* Missing or wrong text: where `<SHA>` and `<HASH>` come from, which secrets and from where, the `deadman-url` step, the
  GitHub token's permissions, the bootstrap's last line, and that preflight cannot say READY without an MT5 box.

**Not rehearsed:** creating the Oracle VM; the real secrets; the restic download from Object Storage; Telegram and the
outside alert; the Mac's ssh alias and bar push; the dashboard tunnel and sign-in; zram on a real kernel; the restored
models (the drill had none; the brain's weekly drill checks them); an MT5 box, its tunnel and engine; the deploy timer
applying a deploy. **A full drill needs the owner:** a free A1 host and the restic password, for about an hour.

**If the bootstrap warns `no zram swap`** (not rehearsed on a real kernel), run these; the last one must list
`/dev/zram0` and nothing else:
```bash
sudo apt-get install -y "linux-modules-extra-$(uname -r)"
sudo modprobe zram; sudo systemctl daemon-reload
sudo systemctl start systemd-zram-setup@zram0.service && sudo systemctl start dev-zram0.swap
swapon --show
```

To restore one file only, restore into an empty folder as in step 2 and copy that file. Stop the service that
writes it first. Restored folders are created owner-only (mode 0700): they hold the databases unencrypted.

**Recover the earlier calendar versions** (finding CALENDAR-LAST-COPY-WINS). `calendar_events` keeps one current copy per
event; `calendar_event_versions` keeps every version with the time it was received. The versions from before that table
existed are only in the nightly backups, so run this once on the brain **before the first retention run below**, which
thins them. It needs no service stopped, under 1 MB of scratch and under 1 MB kept, and takes about 10 minutes:
```bash
cd /opt/goldbot
sudo -u goldbot .venv/bin/python scripts/recover_calendar_versions.py           # dry run: counts, writes nothing
sudo -u goldbot .venv/bin/python scripts/recover_calendar_versions.py --apply   # adds them
sudo -u goldbot .venv/bin/python scripts/recover_calendar_versions.py           # must say: 0 versions to add
```
It only reads the backups and never writes `calendar_events`. Repeating it is safe. Not between 22:00 and 23:30 UTC, nor
during a retention run. `rows dated differently per row than per slot` above 0 means a calendar slot was once run again with
new values; each is dated by its own file, so nothing needs doing. If it names a snapshot it could not read, run it again. Run it again too when health says
`calendar_archive: error calendar versions not recorded`: the news blackout is not affected (the current rows are stored
first), and that night's backup holds the missed copy.

**Monthly retention, on your Mac** (health `backup_prune` reminds you after 45 days). Once, install restic
(`brew install restic`) and store four Keychain items; each `security` command prompts for the value:
```bash
security add-generic-password -a goldbot -s restic-repository -w               # same value as on the brain
security add-generic-password -a goldbot -s restic-password -w                 # from your password manager
security add-generic-password -a goldbot -s restic-retention-s3-access-key -w  # the RETENTION key: access key
security add-generic-password -a goldbot -s restic-retention-s3-secret-key -w  # the RETENTION key: secret
```
Before the very first run, recover the calendar versions (above): the run deletes most of the backups they are in. The
script refuses to prune until `CALENDAR-LAST-COPY-WINS` in `config/findings.yaml` has its `done_on`; pull `main` first.
Then, on the first weekend of each month, from the repository folder:
```bash
scripts/backup_retention.sh --dry-run   # lists what would be forgotten (14 daily, 8 weekly, 12 monthly kept)
scripts/backup_retention.sh             # forgets, prunes, and uploads a marker the brain reads at its next backup
```
The script refuses to run on a goldbot server. After the brain's next backup, `backup_prune` shows OK.
Do not run it between 22:00 and 23:30 UTC (the nightly backup) or on Sunday between 09:45 and 11:00 UTC (the drill).
Its prune deletes data the brain may be reading at that moment. The brain's backup then fails, or the drill fails
loudly, but nothing is lost. If that happens, run the brain's job again afterwards. The script's first step,
`restic unlock`, clears the locks the brain's key could not remove (every lock older than 30 minutes).

**If the drill or a restore says `repository is already locked`:** the brain is running a goldbot version from
before 16 Oct 2026, whose drill took a lock. Deploy the current version; leftover locks need no action. Do not run
`restic unlock --remove-all` on the brain, and never give the brain's key the delete right.

---

### 0.7 The unattended work cycle

A scheduled Claude run (every 4 h, from 2027-01-16 one good run a UTC day; on the operator machine, not on the brain) does the maintenance: health, findings,
releases. Trading does not need it. After each run that ended well, `scripts/cycle_heartbeat.sh <log> <exit code>`
writes `state/cycle_last.json` on the brain, and the health check `work_cycle` tells you when that stops:

| `work_cycle` says | Do |
| --- | --- |
| warn `its sign-in ends from <date>` | On the machine that runs the cycle: `claude auth login` before that date, or `claude setup-token` for a long-lived token. Only you can sign in. |
| warn `last good work cycle ended ... ago` (over 48 h) | The machine slept or is off, or the sign-in ended: wake it, read the newest cycle log, sign in again if it asks. |
| no `work_cycle` line at all | No run has ever reported: the launcher does not call the script. Add it after the `claude` command, with that command's own exit code: save it on the next line (`rc=$?`), because `$?` after a `$(date)` is the date's. |

#### 0.7a Days without a cycle

Nothing trades or stops trading because of it: no engine is running (every broker box is reclaimed), and an engine that
does run manages its own exits.

| | What happens |
| --- | --- |
| Goes on by itself on the brain | Health and its Telegram alerts, the daily findings check, the nightly backup, the weekly restore drill, the monthly review on the 1st, the dashboard, and the outside dead man's switch if the whole brain is lost |
| Stops | Fixes, merges, new releases, dependency updates, the daily scorecard, closing findings (past-due rows then read overdue), and a rebuild of the brain if its host is lost |
| Who tells you | Health `work_cycle` on Telegram, 48 h after the last good run; if it already warns that the sign-in is ending, that one message is all it sends. The findings check (07:15 UTC) reports `CYCLE-STOPPED` on issue #34 and Telegram, 3 to 4 days after the last scorecard |
| The kill/continue read of 2027-01-15 (G3) | Already ruled maintenance (ADR 0125): a missing read gives the same result, never a delay. If no cycle has posted it, the findings check states this default on #34 on 2027-01-16 (`G3-VERDICT-NOTICE`) |
| To start it again | Sign in on the machine that runs the cycle (table above). The next slot continues from the saved notes |

### 0.8 Memory limits on the brain

The scheduler unit has a ceiling (`MemoryHigh=6G`, `MemoryMax=8G`): a runaway job is ended before it takes an engine with it.
The kernel ends a job first, then the scheduler, an engine last (`OOMScoreAdjust`). A new brain gets this from the bootstrap.
A deploy never changes units, so a running brain gets it once, as root, without a restart of anything:

```
sudo install -d -m 755 /etc/systemd/system/goldbot-scheduler.service.d /etc/systemd/system/goldbot-engine@.service.d
printf '%s\n' '[Service]' MemoryHigh=6G MemoryMax=8G MemorySwapMax=1G OOMPolicy=continue OOMScoreAdjust=300 | sudo tee /etc/systemd/system/goldbot-scheduler.service.d/memory.conf
printf '%s\n' '[Service]' OOMScoreAdjust=-500 | sudo tee /etc/systemd/system/goldbot-engine@.service.d/memory.conf
sudo systemctl daemon-reload
```

The three memory limits bind at once. The `OOM*` lines bind at the next start of each unit (the next deploy).
Check what binds, not only what is configured (`systemctl show` prints the configuration):

```
cat /sys/fs/cgroup/system.slice/goldbot-scheduler.service/memory.{high,max,swap.max}
cat /proc/$(systemctl show -p MainPID --value goldbot-scheduler)/oom_score_adj     # 300 after its next start
```

Undo: remove both `memory.conf` files, then `sudo systemctl daemon-reload`.

These drop-ins are declared for health `unit_drift` (0.9) in `goldbot/ops/linux/systemd/dropins/`: change a limit there, in the
unit and here together.

### 0.9 Root-installed units (`unit_drift`)

A deploy updates `/opt/goldbot` and installs **no** systemd unit. Health `unit_drift` compares each goldbot unit and drop-in on
the brain with the running checkout's `goldbot/ops/linux/systemd/` (comments do not count) and warns by name:

| `unit_drift` says | Do |
| --- | --- |
| `differs` / `not installed` | Install the repo's copy, below. |
| `not in the repo` | Made by hand on the brain. Keep it: add the file to the repo (a drop-in under `systemd/dropins/<unit>.d/`) in a PR. Otherwise remove it, then `sudo systemctl daemon-reload`. |
| `in run/systemd/...` or another directory | A temporary unit: a reboot removes it, and until then it hides an installed unit of the same name. Install a real one, then stop it. |
| `can't read` | `ls -l` the file: units are `root:root`, mode 644, directories 755. |
| `can't check` | The checkout has lost its unit files: see `checkout_drift`. |

**Install the repo's copy.** On the operator machine, print one line per unit (edit the `for` list):

```bash
git fetch -q origin && SHA=$(git rev-parse origin/main); D=goldbot/ops/linux/systemd; for U in goldbot-api.service goldbot-news.service; do echo "sudo curl -fsSLo /root/$U https://raw.githubusercontent.com/engraamirkhan/goldbot/$SHA/$D/$U && echo '$(git show $SHA:$D/$U | shasum -a 256 | cut -d' ' -f1)  /root/$U' | sudo sha256sum -c - && sudo systemd-analyze verify /root/$U && sudo install -m 644 -o root -g root /root/$U /etc/systemd/system/$U && sudo systemctl daemon-reload"; done
```

On the brain, keep the present units first (`sudo cp -a /etc/systemd/system /root/units-$(date +%F)`), then run the printed
lines. Nothing restarts. Resource limits bind at the reload, everything else (sandbox, environment, command) at the unit's next
start; the next deploy restarts the goldbot services. **Never restart one by hand within 90 s of a deploy** (it rolls back).
Undo: copy the unit back from that directory, then `sudo systemctl daemon-reload`.

`unit_drift` reads files. It does not see a process that is older than its unit; `systemctl show <unit> -p NeedDaemonReload -p
ActiveEnterTimestamp` does. No Telegram alert is sent (the daily digest lists it).

### 0.10 Closing what a host does not use

Two steps, independent, each with its undo. Neither touches trading, the dashboard or the backups.

**A. The unused listener.** `rpcbind` (port 111) is for NFS, which goldbot does not use. Where avahi is installed, do the
same with `avahi-daemon.socket avahi-daemon.service`.

1. `findmnt -t nfs,nfs4; grep nfs /etc/fstab`: both must print nothing.
2. `sudo systemctl disable --now rpcbind.socket rpcbind.service && sudo systemctl mask rpcbind.socket rpcbind.service`
3. `ss -Hltnu 'sport = :111'` prints nothing, and `goldbot run health` is as before.

Undo: `sudo systemctl unmask rpcbind.socket rpcbind.service && sudo systemctl enable --now rpcbind.socket rpcbind.service`.

**B. sshd options.** No root login, no X11, and forwarding only in the direction the dashboard window of 2.7 uses. A mistake here
locks everyone out of the only host, so the change undoes itself after 10 minutes unless you keep it. Do it in working hours,
with a **first session left open** until the end.

1. In the first session, keep the present settings to compare: `sudo sshd -T | sort > ~/sshd-before.txt`
2. Arm the undo: `sudo systemd-run --unit=sshd-undo --on-active=10min /bin/sh -c 'rm -f /etc/ssh/sshd_config.d/10-goldbot.conf && systemctl reload ssh'`
   and see it waiting: `systemctl list-timers sshd-undo.timer`. Without that line, stop here.
3. Write, test, apply (a bad file is removed, not loaded):
   `printf '%s\n' 'PermitRootLogin no' 'X11Forwarding no' 'AllowTcpForwarding local' | sudo tee /etc/ssh/sshd_config.d/10-goldbot.conf && if sudo sshd -t; then sudo systemctl reload ssh; else sudo rm -f /etc/ssh/sshd_config.d/10-goldbot.conf; fi`
4. `sudo sshd -T | sort | diff ~/sshd-before.txt -`: exactly those three options differ. The file is read before the main one and
   the first value wins; if an option did not change, let the undo run.
5. From the Mac, a **new** connection: `ssh -F ~/.ssh/goldbot.conf -o BatchMode=yes -o ControlPath=none goldbot-brain 'sudo -n true && echo ok'`
   prints `ok`, and the ssh window of 2.7 still opens the dashboard.
6. Only then keep it: `sudo systemctl stop sshd-undo.timer && rm -f ~/sshd-before.txt`.

Undo later: the command inside step 2, with `sudo sh -c`. If nobody can get in and the 10 minutes have passed: the provider's
serial console (Instance, Console connection).

## 1. What runs where

### On the VPS: eight Windows services

The bootstrap script (`goldbot/ops/vps_bootstrap.ps1`) registers these services with NSSM. Each one runs
`C:\goldbot\.venv\Scripts\python.exe -m goldbot.ops.run <command>` (entry points in `goldbot/ops/run.py`), restarts
itself 5 seconds after a crash, starts automatically with Windows, and writes its output to
`C:\goldbot\logs\<service>.log` and errors to `C:\goldbot\logs\<service>.err` (rotated at 10 MB).

| Service | Command | What it does |
| --- | --- | --- |
| `goldbot-supervisor` | `supervisor` | Every 5 s adds up both engines' equity, enforces the combined loss caps (1.5% daily, 4% weekly, 12% drawdown) and writes its heartbeat `state\supervisor.json`. Engines refuse new entries if this heartbeat is missing or older than 60 s. |
| `goldbot-engine-icm` | `engine icm-demo` | Trading engine for the IC Markets demo account (terminal `C:\MT5\ICMarkets`). Proposes entries, manages open trades, runs the shadow book (IC Markets is the canonical-cost broker). |
| `goldbot-engine-vantage` | `engine vantage-demo` | Trading engine for the Vantage demo account (terminal `C:\MT5\Vantage`). |
| `goldbot-api` | `api` | The dashboard and its API on `http://localhost:8787` (only reachable from outside through the Cloudflare tunnel). |
| `goldbot-scheduler` | `scheduler` | Runs the timed jobs below (costs, retraining, tournament, calendar). |
| `goldbot-telegram` | `telegram` | The Telegram bot: sends proposals with Approve/Reject buttons, posts outcomes and staff-agent reports, answers `/status` and `/halt`. |
| `goldbot-news` | `news` | Polls the RSS feeds in `config/settings.yaml` (`news.feeds`) every 300 s, scores gold-relevant headlines, feeds the news-shock blackout. |

The bootstrap script also installs Tailscale and `cloudflared`. goldbot itself only uses `cloudflared` (section 2.7);
Tailscale is optional.

### On GitHub (Actions)

| Workflow | When | What it does | Where results appear |
| --- | --- | --- | --- |
| `data-dukascopy.yml` | Saturdays 03:17 UTC (current year), or by hand (inputs `from_year`/`to_year`, or `months` for a targeted refetch, section 6) | Downloads Dukascopy ticks, builds 1m bars, publishes Parquet files to the release `data-v1`. | Issues `data coverage <year>` (label `data-coverage`); failures as `data-dukascopy failure for <year>` (labels `ci`, `data`). |
| `data-macro.yml` | Tuesdays 04:41 UTC, or by hand | Downloads the FRED macro series (10y real yield, breakeven, broad dollar, gold VIX, 2y yield) and publishes `macro_fred.parquet` to the release `macro-v1`. | Failures as issue `data-macro failure` (labels `ci`, `data`). |
| `research.yml` | By hand only (Actions -> research -> Run workflow; inputs `specialist`, `from_year`, `to_year`, `rationale`, `macro`) | Walk-forward research for one specialist family (`session_open`, `mean_reversion`, `trend`, `breakout`) on the `data-v1` bars; with `macro` ticked, adds the macro features from `macro-v1`. Keeps the trial registry on release `research-v1`. | Issue `research: <specialist>` (label `research`). |
| `ci.yml` | Every push, pull request, or by hand | Pre-commit, backend lint/types, unit (6 shards) and integration (10 shards), frontend lint/types/unit, API contract, browser end-to-end tests, all in parallel (about 3 min; ADR 0035). Locally: `scripts/ci_local.sh` (at most `CI_LOCAL_MAX_JOBS`, default 12, lanes at once). | On a failed push, one issue `CI failure on <commit> (<jobs>)` labelled `ci`, with each failed job's output. |

The VPS does not depend on GitHub to trade. It uses GitHub only to refresh bars (Saturday retrain) and to share
the research trial registry, both through the `github-token` secret (section 2.3).

### Schedule (from `config/settings.yaml`, section `scheduler`)

Weekdays are Mon-Fri. A job missed while the VPS was down is run once on restart if it is not older than its
`max_late_hours`; otherwise it is skipped and the skip is recorded.

| Job | When (UTC) | What it does |
| --- | --- | --- |
| `calendar_archive` | Daily 06:10 | Stores the Forex Factory week in the `calendar_events` table (feeds the news blackout), one current row per event; each changed version is also kept, with its receipt time, in `calendar_event_versions` (0.6). |
| `daily_review` | Daily 06:15 (before the 06:45 morning report) | Learning-ops review of the day before on the three learning hosts: costs per broker and session, fill rate, refusal reasons, volume against the ~290 a day plan, arm health (`breached`/`ok` only), data and clock integrity -> `state/aux/daily_review/<day>.json` (Mondays also `weekly-<sunday>.json` with up to 4 variant proposals for the research director). Retires an arm at its pre-registered H-61 stop (the engine stops its new entries within a minute; its open trades keep every exit) and refits a cost cell after 200 fills. Opens or comments on a `learning-ops` issue on an incident or two low-volume days, and comments once a day on #34, with the `github-token`; without it the text is in `state/aux/daily_review/outbox/`. Its two lines are in the morning report. By hand: `python -m goldbot.ops.run daily-review --date YYYY-MM-DD --dry-run`. Nothing to do. |
| `agents_presession` | Mon-Fri 06:30 | Macro and news analyst writes the pre-session briefing. |
| `nightly_costs` | Mon-Fri 23:10 | Builds each account's spread/slippage cost table `state\costs_<account>.json`, with the swap and commission the terminal reports (`state\broker_terms_<account>.json`, written by the engine every 6 hours); re-runs the account classifier (`state\classifier_<account>.json`) every night while the class is unknown and on Fridays once it is known. Until an account has been classified (1,000+ London/New York ticks logged) or declares `account_class` in `config/accounts.yaml` (icm-demo: `raw`), its engine opens no positions and the health check warns "account class unknown"; a measured class that disagrees with the declared one makes the stricter (Standard) win and the health check warns "declared raw, measured standard: check the account type"; on a Standard account the 15m families except session-open are off. After the cost tables it runs the exploration learner and then the feature snapshots. Arm shares are equal among the enterable arms (`research.exploration.allocator`). The feature snapshots are the point-in-time default-feature row of every gold candidate, up to 600 decision bars a night (newest first; aux.db `exploration_feature_snapshots`). The job's output reports `coverage_1d`. |
| `limits_job` | Daily 23:05 (never after midnight UTC) | ADR 0031: decides the adaptive risk limits of each demo account with ceilings (`icm-demo`) for the next day, from all its demo trades and the shadow book since each model went live. Stored in `core.db` (`adaptive_state`, append-only `adaptive_changes`); the engine applies it at 00:00 UTC. Every change sends you a Telegram FYI (nothing to approve). Health check `limits_controller:<account>` fails when the last decision is more than 26 h old; the engine then trades the default limits. |
| `agents_daily` | Mon-Fri 23:45 | Data steward, risk officer, execution auditor. |
| `saturday_retrain` | Saturday 06:00 | Refreshes bars from `data-v1` and the macro series from `macro-v1` (a macro failure does not stop the retrain), decides waiting challengers (promote/retire). New challengers are retrained only while `research.specialist_retrain` is on; it has been off since 2026-11-13 (ML review: shadow AUC 0.44, 0 live agents), so each agent reports "skipped: specialist retrain retired". |
| `agents_weekly` | Saturday 13:00 | Journal coach, improvement agent, research analyst. |
| `backup` | Daily 22:15 | Brain only: encrypted `restic` backup of the databases, state files, trial registry, models and the brain's own Parquet to Oracle Object Storage, append only (old snapshots are thinned monthly from your Mac to 14 daily, 8 weekly and 12 monthly); result in `state/backup_last.json` (section 0.6). |
| `restore_drill` | Sunday 10:00 | Restores the latest backup to a temporary folder and verifies checksums, database integrity, row counts and model checksums; result in `state/restore_drill_last.json`. |
| `broker_ledger` | Daily 23:25 | Read-only: each account's balance, equity, margin and currency, the deposits and withdrawals in the broker's deal history, the balance tied out against the day's deals, and every goldbot position compared with the broker by position id. Stored in `aux.db`; health check `reconcile:<account>` (section 6, "Broker reconciliation"). |
| `tick_record`, `tick_record_winter` | Daily 21:10 and 22:10 | Read-only, and only while gold is closed (New York's 17:00-18:00 daily break, which is 21:00 UTC in US summer time and 22:00 UTC in winter, or the weekend; the other slot skips): the broker's own XAUUSD ticks of the oldest closed server day not yet recorded (missed days within 7 are back-filled, one a run, and the weekend runs catch up) -> `state/ticks/<account>/<date>.parquet`; days older than `ticks.retain_days` (240) are deleted. Research data for the H-A holiday check; health check `ticks:<account>` (section 6, "Broker tick record"). |

Retired with ADR 0083 (BACKLOG 142, 2026-11-14): `monthly_research`, `gap_watch`, `cpcv_quarterly` and the
brain's `autodisc_nightly`. Nothing to do on the server: the scheduler drops their state at its next start and
health shows no `job:` line for them; a `config/settings.local.yaml` that still names one (or a `gaps:` section)
loads with a warning (delete the lines). CPCV of a gate-passing trial now runs at promotion (the `tournament` job
runs it on demand; ADR 0083 amendment) or by hand (`scripts/research_pass.py --cpcv`); the discovery search stays on
the Mac (launchd, `scripts/autodisc.py nightly`).

Retired with the focus ruling of 2026-12-15, their settings slots removed on 2026-12-31: `tournament`, `research_director`,
`weekly_review`, `discovery_nightly`, `twin_report`, `attribution`, `recalibrate`, `model_watch`, `self_retrain`,
`sr_v4_cost_inputs` (and `_summer`), `sr_v4_harm`, `monthly_walkforward`, `tva_scores`; and `long_history_refresh`. The same
holds for them: no `job:` line, and a server file that names one loads with a warning. Sections below that describe one of
them apply only once it is brought back: its entry in `JOBS` (goldbot/ops/jobs.py) and its slot in `SchedulerSettings` and
`config/settings.yaml`, from git, and its name out of `config.RETIRED_KEYS`.

The staff-agent jobs and headline scoring only run when the `anthropic-api-key` secret is stored; otherwise the
job records "skipped" and headlines are collected unscored. Their total spend is capped by
`agents.monthly_cap_usd` and `news.daily_cap_usd` in `config/settings.yaml`.

---

## 2. First-time VPS setup (do these in order)

### 2.1 Run the bootstrap script

1. Open PowerShell **as Administrator**.
2. Download and run `goldbot/ops/vps_bootstrap.ps1` from the repository (for example open it on GitHub, copy it
   into a file `vps_bootstrap.ps1` on the VPS, then run `powershell -ExecutionPolicy Bypass -File .\vps_bootstrap.ps1`).
3. It installs Python 3.11, Git, NSSM, Tailscale and `cloudflared`; clones the repository to `C:\goldbot`; creates
   `C:\goldbot\.venv` and installs goldbot with the `live` extras (MetaTrader5, keyring, python-telegram-bot);
   installs two MT5 terminals into `C:\MT5\ICMarkets` and `C:\MT5\Vantage`; sets time sync to
   `time.cloudflare.com`; and registers the eight services above. **It does not start them.**

### 2.2 Log in to the two MT5 demo terminals

1. Start `C:\MT5\ICMarkets\terminal64.exe`, open your IC Markets **demo** account (File -> Login to Trade
   Account), tick "save password", and confirm `XAUUSD` is in Market Watch.
2. Do the same with `C:\MT5\Vantage\terminal64.exe` and your Vantage **demo** account. Vantage may call the symbol
   `XAUUSD+`; the engine resolves it.
3. Check the server names against `config/accounts.yaml`: `icm-demo` expects `ICMarketsSC-Demo`, `vantage-demo`
   expects `VantageMarkets-Demo`. If your terminal shows a different server name, change the `server:` line
   of that account in `config/accounts.yaml`.
4. Allow algorithmic trading in each terminal (Tools -> Options -> Expert Advisors).

### 2.3 Store the secrets (keyring)

goldbot never reads secrets from files in the repository. You type each one once into a hidden prompt and it
goes into Windows Credential Manager under the service name `goldbot`. The engine services cannot ask you for a
missing secret (they run in the background with no window), so store everything **before** starting services.

MT5 demo accounts (asks for the login number, then the password; both go into the keyring, never into
`config/accounts.yaml`, which is in the public repo). The IC Markets demo is on server `ICMarketsSC-Demo`:

```powershell
cd C:\goldbot
.\.venv\Scripts\python -m goldbot.ops.accounts add icm-demo
.\.venv\Scripts\python -m goldbot.ops.accounts add vantage-demo
.\.venv\Scripts\python -m goldbot.ops.accounts list
```

`list` should show `password_stored=yes` and a login number for both demo accounts. (They are stored as keys
`mt5-login-icm-demo` / `mt5-icm-demo` and `mt5-login-vantage-demo` / `mt5-vantage-demo`.) Never put a login or
password in a file in `C:\goldbot`; a test fails CI if `config/accounts.yaml` ever carries a login.

Other secrets: each command asks `value for <key>` and hides what you type.

| Key | Command | Used by | Without it |
| --- | --- | --- | --- |
| `telegram-bot-token` | `.\.venv\Scripts\python -m goldbot.ops.accounts set telegram-bot-token` | `goldbot-telegram` | The Telegram service stops at start with "no telegram-bot-token in the keyring". |
| `anthropic-api-key` | `.\.venv\Scripts\python -m goldbot.ops.accounts set anthropic-api-key` | `goldbot-scheduler` (staff agents), `goldbot-news` (headline scoring) | Staff agents are off; headlines are kept but not scored, so there is no news-shock blackout (calendar blackouts still work). |
| `github-token` | `.\.venv\Scripts\python -m goldbot.ops.accounts set github-token` | `goldbot-scheduler` (bar refresh from `data-v1`, shared trial registry on `research-v1`) | The trial registry stays local to the VPS. Use a GitHub token for `engraamirkhan/goldbot` that can read and write release assets (Contents: read and write). Comments on issue #34 need Issues: read and write. The findings register also needs Dependabot alerts: read, else its update check reads "can't check". |

**Retired keys (ADR 0066): delete them after the cleanup release is deployed.** `tradingview-sessionid`,
`tradingview-sessionid-sign`, `tradingview-webhook-secret` and `tradingview-ideas-cookie` are read by nothing any
more: the chart pull and the webhook are gone, and the author-ideas feed (2.7f) sends no cookie. On the brain the
secret store is `/opt/goldbot/state/.secrets.json` (see 0.4). Once, as the `ubuntu` user, after the deploy:

1. Check that no code reads them (prints nothing):
   `grep -rn "tradingview-sessionid\|tradingview-webhook-secret\|tradingview-ideas-cookie" /opt/goldbot/goldbot`
2. See which are stored (names only, never values):
   `sudo -u goldbot /opt/goldbot/.venv/bin/python -I -c 'import json; print(sorted(k for k in json.load(open("/opt/goldbot/state/.secrets.json")) if k.startswith("tradingview")))'`
3. Delete them (the file keeps mode 600):
   `sudo -u goldbot sh -c 'umask 077 && cd /opt/goldbot/state && /opt/goldbot/.venv/bin/python -I -c "import json; d=json.load(open(\".secrets.json\")); [d.pop(k, None) for k in (\"tradingview-sessionid\", \"tradingview-sessionid-sign\", \"tradingview-webhook-secret\", \"tradingview-ideas-cookie\")]; json.dump(d, open(\".secrets.new\", \"w\"))" && mv -f .secrets.new .secrets.json'`
4. Step 2 again prints `[]`.

On a host with an OS keyring (the Windows VPS, a Mac) the same keys go with `python -m keyring del goldbot <key>`.
A `goldbot accounts delete <key>` command replaces these lines once it exists (BACKLOG, "accounts delete").

> **Check before starting services: which Windows user the services run as.** Windows Credential Manager is per
> Windows user. The bootstrap script registers the services with NSSM's default account and does not set one. If
> the services run as a different user from the one that stored the secrets above, they will not find them
> (symptoms: `goldbot-telegram` says "no telegram-bot-token in the keyring", engines crash asking for a
> credential). The fix is outside this repository: open each service with `nssm edit <service>` and, on the
> "Log on" tab, set it to the Windows account you used for the commands above. This step is not automated or
> tested by goldbot.

### 2.4 Edit `config/settings.yaml`

Open `C:\goldbot\config\settings.yaml` in Notepad. The file is checked strictly: a misspelt key stops every
service at start, so copy the key names exactly.

1. **Telegram allow-list.** There is no `telegram:` section in the file yet. Add one at the end (numbers only,
   no quotes; the second id is optional, for a backup phone account):

   ```yaml
   telegram:
     allowed_user_ids: [<your numeric Telegram user id>]
   ```

   The engines and the Telegram bot read this list; `config/accounts.yaml` also has an `allowed_user_ids` line,
   but nothing reads that one. To find your numeric id see section 2.8.
2. **News feeds.** `news.feeds` lists four RSS feeds (`forexlive`, `fxstreet`, `fed_press`, `bls`). They could not be
   tested from a development sandbox. Leave them for now; section 4 tells you how to check them after the first
   hour and replace any that fail (`<name>: <url>` lines under `feeds:`).
3. Leave `agents.monthly_cap_usd` (40) and `news.daily_cap_usd` (0.50) unless you want a different spend cap.

Note: the `risk:` section of `settings.yaml` is **not** passed to the engines today; the RiskGate uses its
built-in defaults in `goldbot/risk/gate.py` (currently the same numbers). Changing `risk:` values has no effect on
trading until that is wired in through a code change.

### 2.5 Load the bar history (recommended)

The engines warm-start from the 1m bars in `C:\goldbot\data`; without them a 1h agent needs weeks of live ticks
before it can decide. The Saturday retrain refreshes them, but load them once now:

```powershell
.\.venv\Scripts\python scripts\fetch_data_release.py --years 2024 2026 --macro
```

`--macro` also loads the macro series (release `macro-v1`, published since 2026-10-13 and refreshed every Tuesday
by `data-macro`) into the store; `macro 0` means nothing new since the last load. The engines do not use them yet;
research does.

**positioning-v1 is retired.** Do not download or use release `positioning-v1` (COT and GLD holdings): its rows carry
look-ahead timestamps (every legacy row is stamped 2026-10-31), and market data is never published (data-local-only
policy). The `data-positioning` workflow and `fetch_data_release.py --positioning` are gone. Build the positioning
file locally (`scripts/positioning_data.py`, `goldbot/data/positioning_local.py`) and pass it to
`research_pass.py --positioning <file>`; the engines do not use it. The release itself is left for the owner to delete.

If the repository is private this needs a GitHub token. The script has a `--token` option, but do not type a
token on the command line (it stays in the PowerShell history); skip this step instead and let the first Saturday
retrain load the bars with the stored `github-token`.

### 2.6 Build the dashboard

The API serves the dashboard from `C:\goldbot\web\dist` (not in the repository). `vps_bootstrap.ps1` installs
Node.js 22 (as CI) and builds it; `vps_update.ps1` rebuilds it when `web/` changes. To build by hand:

```powershell
cd C:\goldbot\web
npm ci
npm run build
cd C:\goldbot
```

### 2.6b UI snapshots: before/after shots for every UI change (developer machine)

Every screen and tab, desktop 1440 and phone 390, light and dark, from the seeded e2e server (no real data). Run it
on the base branch and again on the change, and attach both sets to the review (ui-ux-designer Definition of done):

```bash
npm --prefix web run build && node scripts/ui_snapshots.mjs before
# ... the UI change, then:
npm --prefix web run build && node scripts/ui_snapshots.mjs after
```

Shots land in `~/tmp/ui-shots/<label>/<viewport>-<theme>/` (nothing is written in the repo). `fold-*.png` is what
the owner sees on opening Home and Trades; the full-page shots stretch the page, so the phone's bottom bar shows
mid-page and the desktop rail stops at 900 px there (not a bug in a real browser). `UI_SHOTS_VIEWPORTS=desktop,phone,narrow`
adds 360 px; `PYTHON`, `UI_SHOTS_PORT` (default 8795) and `PW_CHROMIUM_PATH` as for the e2e tests.

### 2.7 Cloudflare tunnel (dashboard from your phone, no VPN)

**On the brain**: `goldbot-dashboard-tunnel.service`, a free Cloudflare "quick tunnel". No account, no token, no cost. It runs as a
throwaway user that cannot read goldbot's files, starts at boot and never gives up.

- **The address is random and changes at every start of the unit, every reboot included.** A goldbot deploy does not restart it.
  The Telegram service reads the address from the tunnel each minute and sends you a new one, once. You sign in again there.
- The address is private: it is not in the repo, in health or in goldbot's log. The dashboard's own login (email, password or
  code, authenticator) is what protects it. The API's documentation pages and schema are not served.
- No uptime promise and no fixed name: both need a Cloudflare account and a domain (a *named* tunnel).

| `dashboard_tunnel` says | Do |
| --- | --- |
| fail `the tunnel is not connected` | `journalctl -u goldbot-dashboard-tunnel -n 30` (it prints the address: **never paste this output** anywhere). No network: it comes back by itself. `failed to request quick Tunnel` or `429`: the provider refuses for now; it tries again, at most every 5 minutes, leave it. Connected earlier and now `Unauthorized` or `tunnel not found` over and over: `sudo systemctl restart goldbot-dashboard-tunnel` (new address). Meanwhile: the ssh window below. |
| warn `has not been sent yet` for more than 2 minutes | The Telegram service: `journalctl -u goldbot-telegram -n 50 \| grep 'address pass'`, `heartbeat:telegram`. |
| no line, but you expect one | The unit is not enabled: `sudo systemctl enable --now goldbot-dashboard-tunnel`. |

Without a tunnel, from the Mac: `ssh -F ~/.ssh/goldbot.conf -L 8787:localhost:8787 goldbot-brain`, then <http://localhost:8787>.

**Starting it, also beside a tunnel somebody started by hand (`<old unit>`).** Two tunnels can run side by side, so the
dashboard stays reachable.

1. Install the unit: 0.9, with `goldbot-dashboard-tunnel.service` in the list. Nothing starts.
2. `sudo systemctl enable --now goldbot-dashboard-tunnel`. Telegram sends the address within about a minute.
3. On the brain, check the running process itself. The first line shows `Uid` as one number of 61184 or more four times,
   `CapEff` all zeros and `NoNewPrivs` 1. The second (inside its view of the disk, as its user) and the third (inside its
   network filter; `200` first, as proof that the test itself works) both end in `blocked`:
   `P=$(systemctl show -p MainPID --value goldbot-dashboard-tunnel); grep -E '^(Uid|CapEff|NoNewPrivs)' /proc/$P/status`
   `U=$(stat -c %u /proc/$P); sudo nsenter -t $P -m -S $U -G $U /bin/sh -c 'ls / >/dev/null && { ls /opt/goldbot >/dev/null 2>&1 && echo OPEN || echo blocked; }'`
   `sudo /bin/sh -c 'echo $$ > /sys/fs/cgroup/system.slice/goldbot-dashboard-tunnel.service/cgroup.procs && curl -s -m 5 -o /dev/null -w "%{http_code}\n" http://127.0.0.1:20251/ready && { curl -s -m 5 -o /dev/null http://169.254.169.254/ && echo OPEN || echo blocked; }'`
4. From outside, on the Mac. It must print `200`, then `closed`, and shows no address:
   `A=$(ssh -F ~/.ssh/goldbot.conf -o BatchMode=yes goldbot-brain curl -s http://127.0.0.1:20251/quicktunnel | sed -E 's/.*"hostname":"([^"]+)".*/\1/'); curl -s -o /dev/null -w '%{http_code}\n' "https://$A/api/auth/state"; curl -s "https://$A/openapi.json" | grep -q '"paths"' && echo OPEN || echo closed`
5. `goldbot run health | grep dashboard_tunnel` is OK: the owner has the address. Only then, if there is one:
   `sudo systemctl stop <old unit>`. Its address is dead for good.

Undo before step 5: `sudo systemctl disable --now goldbot-dashboard-tunnel`; the old address was not touched. After it no command
brings the old address back: fix the unit, or use the ssh window.

**On a Windows VPS** (named tunnel):

1. In the Cloudflare Zero Trust dashboard create a tunnel and a public hostname for it; route the hostname to
   `http://localhost:8787`.
2. On the VPS, in an Administrator PowerShell: `cloudflared service install <tunnel token>`. The token is a
   secret: type it on the VPS only.
3. The dashboard enforces its own login (email, password, authenticator code) and roles on the public URL.

The tunnel only carries the dashboard. The TradingView chart-data path (webhook alerts, direct pull, CSV import,
TradingView features and specialists) was retired on 2026-11-02 (ADR 0066): the engine trades on the broker's own
real-time prices. Its setup steps, formerly sections 2.7b, 2.7c and 2.7d, are kept in the repository history. The
data it collected stays on the brain (`state/tv.db`, `data/tv_indicators`) and in the backups. The author-ideas feed
stays (2.7f).

### 2.7e The three indicators on the MT5 chart (requires owner approval; not installed)

**Status: requires owner approval; not installed.** Nothing copies these files to the MT5 box; the terminal and the
bridge are untouched. They are display aids only: goldbot's decisions keep coming from the Python code, never from
these plots.

`goldbot/ops/linux/mt5/indicators/` holds MQL5 ports of the three indicators goldbot computes in Python, with the
same inputs and defaults (pinned by `tests/test_mql5_ports.py`); each evaluates closed bars only, so nothing repaints:

| File | Mirrors |
|---|---|
| `goldbot_structure.mq5` | `features/smc_replica.py` structure (BOS/CHoCH), equal highs/lows, FVG, golden zone |
| `goldbot_sr_boxes.mq5` | `features/smc_replica.py` boxes and break-and-close, candle class; `features/box_course.py` next box |
| `goldbot_money_flow.mq5` | `features/smc_replica.py` money flow (tick volume) and `features/mfi_signals.py` signals |

They have not been compiled in CI (no MetaEditor there). Once the owner approves, on the MT5 box over VNC:

1. In MT5: File -> Open Data Folder; copy the three `.mq5` files into `MQL5/Indicators/goldbot/`.
2. Open each in MetaEditor (F4) and Compile (F7); fix any error in the repo first, never only on the box.
3. In the Navigator, refresh Indicators and drag each one onto the XAUUSD chart; keep the default inputs.
4. To remove: delete the indicator from the chart (the box rectangles go with it) and the files from the folder.

### 2.7f TradingView author ideas (the authors you follow; ADR 0059; Claude runs it)

goldbot follows the published ideas of the TradingView authors in `tv_ideas.authors` (KnightsofGold, Goldviewfx,
ArmanShabanTrading). It reads TradingView's public ideas listing and each idea's page data, sends no cookie, never
writes to TradingView, and spaces requests at least 3 s apart (2 s for the one-time back catalogue). The text stays
in `state/tv_ideas.db` on the brain and in `raw/tv_ideas/` on the Mac, never in the repo. Nothing for you to do.

On the brain (no secret needed; the release with `tv-ideas` deployed and healthy):

1. One poll by hand first: `goldbot run tv-ideas poll` must print `tv-ideas poll: ok`.
2. Install and start the unit from root's own clone of the deployed commit `<SHA>` (the full 40-character commit
   `goldbot-deploy` last recorded in `/var/lib/goldbot-deploy/deploys.jsonl`; docs/AGENT_STANDARDS.md "Root-run
   tooling"). Never install it from `/opt/goldbot`, which the service user can write:
   `sudo env S=<SHA> U=goldbot-tv-ideas bash -c 'set -e; [ ${#S} = 40 ]; d=$(mktemp -d /root/goldbot-ops.XXXXXX); trap "rm -rf -- $d" EXIT; git clone -q --filter=blob:none --no-checkout https://github.com/engraamirkhan/goldbot.git $d/r; git -C $d/r merge-base --is-ancestor $S origin/main; git -C $d/r checkout -q --detach $S; install -m 644 -o root -g root $d/r/goldbot/ops/linux/systemd/$U.service /etc/systemd/system/; systemctl daemon-reload' && sudo systemctl enable --now goldbot-tv-ideas`
   Repeat this line when a release changes `goldbot-tv-ideas.service` (the installed unit is a copy).
3. Check: `systemctl is-active goldbot-tv-ideas` = active; `journalctl -u goldbot-tv-ideas -n 5` shows
   `tv-ideas poll: ok`.
4. Rollback: `sudo systemctl disable --now goldbot-tv-ideas`. The file stays, and polling resumes where it stopped.

On the Mac (research copy, one-time, resumable):
`python -m goldbot.ops.run tv-ideas backfill --state raw/tv_ideas`, then
`python -m goldbot.ops.run tv-ideas summary --state raw/tv_ideas` and
`... export --state raw/tv_ideas --out raw/tv_ideas` (Parquet). Run it only by hand; never run `follow` on the Mac.
After a parser change, `tv-ideas reparse --state DIR` recomputes the parsed levels; the text is never changed.

Point in time: join on `available_utc` only. Live rows are available when we first held the full text. Rows with
`backfilled=1` are available at TradingView's time + 900 s (the author's claim). `edited` ideas have later
versions or updates, each with its own time.

The `tv_ideas` health line was removed under the focus directive 2026-12-15 (no consumer; the service is disabled
on the brain, its code goes in W2). A TradingView block or a change to the endpoint shows as failed polls in `journalctl`. The service backs
off (5 min doubling to 6 h, never faster than the 12-minute poll).

### 2.8 Telegram bot with @BotFather

1. In Telegram, open **@BotFather**, send `/newbot`, choose a name and a username. BotFather replies with the bot
   token. Store it with `.\.venv\Scripts\python -m goldbot.ops.accounts set telegram-bot-token` (section 2.3) and
   delete BotFather's message.
2. Open a chat with your new bot and press **Start**. A bot cannot message you until you have done this.
3. Your numeric user id: either use any "user info" Telegram bot (outside goldbot), or use goldbot itself: put a
   placeholder id such as `[1]` in `telegram.allowed_user_ids`, start the service
   (`nssm start goldbot-telegram`), send `/status` to your bot, then open
   `C:\goldbot\logs\goldbot-telegram.err` and find the line `command from non-owner <number> ignored`. That
   number is your id. Put it in `settings.yaml` in place of the placeholder and run
   `nssm restart goldbot-telegram`.

### 2.9 Start the services

Start the supervisor first (engines block entries until its heartbeat exists), then the rest. In an
Administrator PowerShell:

```powershell
nssm start goldbot-supervisor
nssm start goldbot-api
nssm start goldbot-telegram
nssm start goldbot-news
nssm start goldbot-scheduler
nssm start goldbot-engine-icm
nssm start goldbot-engine-vantage
```

`nssm status <service>` shows whether
a service is running; if one keeps restarting, read its `.err` file in the logs folder.

### 2.10 Dashboard first run: create the owner account

0. Before the first start of `goldbot-api`, name the owner in the server's own settings file (never in
   `config\settings.yaml`: the repository is public). Create or edit `C:\goldbot\config\settings.local.yaml`
   (not tracked by Git) and add:
   ```yaml
   auth: {owner_email: you@yourdomain}
   ```
   Then `nssm restart goldbot-api`. Without it the setup form refuses with "auth.owner_email is not set", and any
   other email is refused. Only this address can ever hold the owner role. If the address in the file and the
   owner account in `state\aux.db` ever differ, the API log warns "dashboard owner account(s) do not match
   auth.owner_email" and changes nothing: correct the file.
1. While no user exists, the API prints a one-time setup code at every start. Open
   `C:\goldbot\logs\goldbot-api.log` and find the latest line
   `goldbot first-run: open the dashboard and create the owner account with setup code <code>`.
   The code changes every time the API restarts, so always use the newest line.
2. Open your tunnel hostname in a browser. The login page offers the setup form: enter the **Setup code**, your
   email (the `owner_email` above) and a password of 12+ characters, then **Create owner account**.
3. The page shows an authenticator enrolment (an `otpauth://` link/QR) and **10 recovery codes**. Add the
   enrolment to your authenticator app; every later sign-in, and every re-arm, needs the 6-digit code from it.
   Copy the recovery codes into your password manager now: they are shown once (only their hashes are stored).
   Each one signs you in once if the authenticator is lost.
4. Other people: **Users** tab (owner only) -> email + role (`viewer` or `approver`; the owner role is never
   granted) -> **Create invite link**, and send them the link (72 h, single use). Approvers can approve, reject
   and halt; only the owner can re-arm, invite, change roles and manage users. Nobody can create an account any
   other way.

**Passwords and lost authenticators**

| Situation | What to do |
| --- | --- |
| Anyone wants a new password | Signed in: **Account** tab -> current password + authenticator code + new password (12+ characters, different from the current one). Their other sessions are signed out. |
| An approver or viewer forgot their password but has the authenticator | Login page -> **Forgot password** -> email, a current code, new password. All their sessions are signed out and you get a Telegram notice; if you did not expect it, **Disable** the account. Five wrong attempts lock that email for 15 minutes (20 from one network address lock that address). |
| You (the owner) forgot your password | Login page -> **Forgot password** -> email, a current authenticator code, new password **and one unused recovery code** (the code is spent). The authenticator alone never resets the owner. You get a Telegram notice either way. |
| An approver or viewer lost the authenticator | Owner: **Users** -> **Reset link** on their row, and send them the link (24 h, single use). It sets a new password and a new authenticator and signs them out everywhere. |
| You (the owner) lost the authenticator | No reset link works for the owner account (a stolen session must not be able to reset it). Login page -> **Use a recovery code** -> email, password and one unused recovery code. Enrol the new authenticator it shows; the old one stops working. Then get 10 fresh codes (`POST /api/auth/recovery/codes` with password + new code; there is no button yet). The old codes stop working. |
| You lost the authenticator and every recovery code, or the password and the authenticator | On the server: stop `goldbot-api` and ask a Claude session to reset the owner in `state\aux.db`. There is no remote path, by design. |
| A sign-in says "too many attempts" | Wait 15 minutes after the last failure; the counter is kept in `state\aux.db`, so restarting the API does not clear it. Someone who knows your email can keep it locked this way; the audit log shows the failures and their address. |
| Re-arm or auto mode says "too many attempts" (Telegram notice: wrong authenticator codes) | Five wrong codes lock re-arm and auto mode (dashboard and Telegram) for 15 minutes; sign-in, **/halt**, **/mode propose** and **/mode account** still work. If it was not you, someone holds a signed-in session: on the server, from the goldbot directory, run `python -m goldbot.ops.run revoke-sessions` (signs every account out; add `--state <dir>` if state is elsewhere: it refuses a directory without aux.db), then change your password. Failed sign-ins also lock re-arm and auto mode for the same 15 minutes. |
| Someone should lose access | Owner: **Users** -> **Disable** (signs them out at once) or **Sign out everywhere**; **Enable** restores the account. The owner cannot be disabled or demoted. |

| You (the owner) want to sign in without typing the password | Login page -> **Email me a sign-in link** -> your email -> **Send the link**. The page always says "If this address can use email sign-in, a link is on its way", whatever address is typed. Open the link on the device you want to sign in on, then enter the **authenticator code**: the link replaces the password, never the code. It works once, for 15 minutes; asking again or using a link cancels the others. At most 3 requests an hour per address and per network address. The option only appears once mail is set up (below). |

Every one of these is recorded in the audit log (`state\aux.db`, table `audit`; the state-files table in section 3 shows how to read it).

**Email sign-in link: one-time mail setup (owner only, optional)**

The link is sent with plain SMTP and STARTTLS. Gmail is free: it needs 2-Step Verification on the Google account and
an App Password (Google Account -> Security -> 2-Step Verification -> App passwords; name it `goldbot`; Google shows
16 letters once).

1. Store the App Password in the server's keyring (never in a file, an env var or the repository). On the brain
   `goldbot accounts set smtp-password`; on the Windows VPS
   `.\.venv\Scripts\python.exe -m goldbot.ops.accounts set smtp-password`. Paste it at the hidden prompt.
2. Add to the server's `config/settings.local.yaml` (not tracked by Git; placeholders shown, use your own values):
   ```yaml
   auth:
     owner_email: you@example.com
     mail:
       enabled: true
       host: smtp.gmail.com
       port: 587
       from_address: you@example.com       # the Gmail account the App Password belongs to
       dashboard_origin: https://dash.example.com   # your tunnel hostname, https only
   ```
3. Check it: `goldbot run mail-test` (VPS: `python -m goldbot.ops.run mail-test`) sends a test email to
   `auth.owner_email` and prints only `sent`, `not sent: <error type>` or what is missing. Then restart the API
   (`sudo systemctl restart goldbot-api`, VPS: `nssm restart goldbot-api`) so the login page offers the link.
4. If a link never arrives: the API log says `email sign-in link not sent: <error type>` (never the address or the
   link), and the audit table has `email_link_send_failed`. `SMTPAuthenticationError` means the App Password is wrong
   or revoked: store a new one (step 1); no restart is needed. If the audit table has `email_link_rate_limited`
   instead, the 3-an-hour limit was hit: wait an hour or sign in with the password. The `email_link` health check
   warns when that happens 3 or more times in 24 h. To turn the feature off, set `enabled: false` and restart the API.
5. Every sign-in with a link sends you a Telegram notice and an email ("new sign-in with an emailed link": time and a
   rough network such as `203.0.x.x`, never the link). If it was not you, your mailbox and your authenticator are
   both exposed: run `python -m goldbot.ops.run revoke-sessions` on the server (signs everyone out and cancels every
   open link), set `enabled: false`, then change your password and your email password. The accepted risk and its
   limits are in [ADR 0013](decisions/0013-email-sign-in-link-accepted-risk.md).

**Sign-in code by Telegram (owner only; no mail needed)**

The owner can sign in with the password and a 6-digit code sent to the goldbot Telegram chat instead of the
authenticator ([ADR 0028](decisions/0028-email-code-sign-in.md), amended 2026-10-17). Setup, once:

0. Store your Telegram user id (the same number as in `telegram.allowed_user_ids`; you can see it by sending `/start` to
   `@userinfobot`) in the server's keyring, never in a file or this chat: on the brain
   `goldbot accounts set telegram-owner-chat-id` (VPS:
   `.\.venv\Scripts\python.exe -m goldbot.ops.accounts set telegram-owner-chat-id`), paste the number at the hidden
   prompt (a prompt needs a terminal; piped input is not accepted), and restart the API (`sudo systemctl restart goldbot-api`, VPS: `nssm restart goldbot-api`). The bot token is the one the
   Telegram service already uses (`telegram-bot-token`). Turn on Telegram's two-step verification
   (Settings -> Privacy and Security) first: it is what protects this path. The chat must be your private chat with
   the bot (send it `/start` once); a group never works, and nothing is sent if the id is missing, not allowed or not
   a private chat (audit `code_channel_unavailable`). The login page then offers "Send me a code".
   `auth.code_channel: mail` switches back to the email path described in the previous section's steps 1-3.

The rest applies to either channel:

1. The code is checked with a secret key kept in the server's keyring as `email-code-hmac-key` (32 random bytes,
   created on the first request; never in `aux.db` or a backup). The VPS needs a real keyring: the
   `state/.secrets.json` fallback is for the brain only. If the keyring cannot be read, or the stored key is not
   32 bytes of hex, email codes stay off (the login page shows only the authenticator) and the API log says
   `email codes off: email-code-hmac-key ...`. To rotate the key (open codes stop working): brain
   `goldbot accounts set email-code-hmac-key`, VPS `.\.venv\Scripts\python.exe -m goldbot.ops.accounts set
   email-code-hmac-key`, paste 64 hex characters (for example from `python -c "import secrets; print(secrets.token_hex(32))"`),
   then restart the API.
2. A code works once, for 10 minutes; 3 wrong codes kill it; a resend (not before 60 s) cancels the old one. Mail
   shares the link's limit: 3 an hour per address and per network address. Wrong codes count towards the sign-in
   lockout.
3. After an email-code sign-in, **invite, reset link, role change, disable, enable and sign out everywhere** also ask
   for the authenticator code (or a recovery code, which is spent). Re-arm, auto mode, password change and new
   recovery codes ask for the authenticator as before. Approve, reject and halt never ask.
4. Three codes killed by wrong guesses, or one sign-in lockout, within 24 h **suspend email codes** (one Telegram
   notice; audit `email_code_suspended`): the page still answers but no email is sent. Sign in once with the password
   and the authenticator code to switch them back on (audit `email_code_resumed`).
5. Every Telegram-code sign-in sends a Telegram notice, writes the audit row `tg_code_login`, and shows a banner on the
   dashboard after every owner sign-in (time, a rough network such as `203.0.x.x`, last 7 days) with **Sign out
   everywhere** (after a code sign-in it asks for your authenticator code). If it was not you, someone has your
   password: sign out everywhere (or run `python -m goldbot.ops.run revoke-sessions` on the server), change your
   password. The code message is deleted from the chat once used, replaced or expired. Turn codes off at once (remove
   `telegram-owner-chat-id` from the keyring, restart the API) on any live-money incident or if Telegram two-step
   verification is off on your account (ADR 0028's revert trigger). With `auth.code_channel: mail` the notice is also
   emailed and the trigger is the Gmail account losing 2-Step Verification.

---

## 3. Daily operation

### Approving or rejecting an entry

An engine only proposes an entry; nothing is opened without your approval. Each proposal shows account,
direction, lots, entry, stop, target, probability and spread, and must be decided **within 90 seconds** or it
expires (`EXPIRED_UNAPPROVED`).

* **Telegram:** tap **Approve**, or one of **Reject: news / cost / discretion / duplicate / other**. The bot
  replies "sent to the engine", then posts the outcome (APPROVED / REJECTED / EXPIRED).
* **Dashboard:** **Approvals** tab, same buttons.
* The first decision wins (Telegram or dashboard). After an approval the engine re-runs the RiskGate at the
  current price; if a limit is hit at that moment the order is still refused.
* The reject reason matters: it is how the journal coach measures whether your vetoes add value.

Everything after entry is automatic: the stop and target are attached at the broker, time exits and
reconciliation run without asking. **Exits are never gated by approval or by a halt.**

### Halt and re-arm

* **Halt** stops new entries on every engine. Open positions keep their stops and exits.
  * Telegram: `/halt` (optionally `/halt <reason>`), or on the dashboard: **Overview** -> **Halt new entries**
    (any approver).
  * It is recorded in `state\control.json`.
* **Re-arm** (resume entries) is only possible on the dashboard, by the owner: **Overview** -> enter the 6-digit
  authenticator code -> **Re-arm**. Telegram `/rearm` only tells you to use the dashboard. The same re-arm also
  clears an engine's 12% drawdown halt (the kill switch, which closes every position at market when it trips); each
  engine applies it once, and a restart does not clear the halt.
* **Warning: if the kill switch trips, every open position on the account is closed at market, including trades you
  opened by hand on other symbols** (any symbol, any magic; ADR 0016 amendment, BACKLOG 62). There is no prompt
  first: exits are never gated. A symbol with no live quote is retried until it closes. Pending orders you placed by
  hand are not cancelled; delete them yourself after a trip. Keep manual trades off this account if you do not want
  them closed.
* `/status` on Telegram shows whether entries are halted, the approval mode and how many proposals are pending.
* **Health `kill_switch:<account>`** (WARN on Telegram 5 min after a 12% trip, FAIL after 30 min of open market):
  the kill switch could not close every position yet; the engine re-sends each due close every tick. Check
  `engine:<account>` for a broker or quote fault, then close the listed positions by hand in the MT5 terminal. The
  check clears when the engine reads the whole account flat. Outside market hours it stays a WARN: the closes go out
  when the market opens.

### Closes not filled (health `engine:<account>`: "decided close(s) not filled")
FAIL when a close the engine decided (any reason: a time exit, a hold, the kill switch, a stop) has been due for more than
5 minutes with its market open. It names each position by its ticket's last four digits, with its symbol and reason; every
book of the account counts. The market is the close's own symbol's: its session, its exchange's holidays and early closes, or
a broker that answers "market closed" and has not quoted for 4 minutes (for 6 hours at most), all count as closed. The engine
keeps sending the close: each second for 30 refusals in a row, then at most 5 s apart (30 s for a scheduled exit short of
its stop), and up to 15 min apart while the broker answers "market closed"; that wait ends when the session opens or the
first quote comes, and for 15 minutes from then a close is sent at least every 5 s. The time runs from the engine's start or the
market's opening, whichever is later. A stopped engine is reported by the state's age and `engine_loop:<account>`, not here.
1. Read the retcode of the position's newest rows in the decisions journal, and the engine log for `refused` or `raised`.
2. The position is open in the MT5 terminal: fix the cause (terminal logged out, trading disabled, symbol hidden or closed),
   or close it by hand. The engine records it from the broker's deal.
3. The position is no longer in the terminal: its exit deal is missing from the broker's history or the history cannot be
   read (`positions_unreadable`). Nothing is at risk; the engine asks again until the deal shows. Health says "already gone
   at the broker" and only warns.
4. "How long the decided closes have been due cannot be read": the engine could not write the list (FAIL while closes are
   due, else WARN). Compare the terminal's open positions with `closes_due` in the engine state, and read the engine log
   for `due closes not published`.
The line clears on the next state write after the close is filled or recorded.

### Exit step failing (health `engine:<account>`: "exit step failing")
FAIL when an exit step of one position (its stop check, trail, hold, exit policy, reconciliation, ...) raised an error 5
minutes ago or longer and has not succeeded since. It names the position by its ticket's last four digits, with its symbol,
arm, step and error type. New entries on the whole account are refused from the first failure until that step succeeds for
that position or the position is gone. An exit policy is tried again at every
15m close. Another step that runs only at a bar close (a runner trail, the GEO level) is tried again at its next such close,
so the block can last that long. "stop move" (a stop or target sent again by the reconcile or the Friday rule raised) ends
when the broker shows both. "RoundNotRun": the positions could not be read when the step was due. The other exits, and the broker's own stop and
target, keep working. A restart does not clear it: the fault is saved with the open trades.
1. Read the engine log for `<step> of position ... raised`, and the `exit_faults` rows of the engine state file.
   One bridge time-out (`TimeoutError`, `BridgeUnavailable`) and no more of them needs no fix and no deploy: the block ends
   by itself at the first clean bar after the step's next try (the next 15m close for an exit policy, up to 4 h or a day for a trail).
2. Anything that repeats: fix the cause and deploy. The block ends at the first clean bar after the step succeeds.
3. If it cannot be fixed soon, close the position by hand in the terminal: once it is gone the block ends the same way.
The step "saved exit faults (UnreadableFault)": after a restart the saved faults of these positions could not be read, so
which step failed is not known. The engine runs and all exits work; entries stay blocked until each named position is gone,
by its own exit or closed by hand. A further restart does not end it.
"Cannot be read" (WARN): the engine could not write or health could not read a row; look for `exit faults not published`.

### Demo risk limits (ADR 0032)

* `icm-demo` trades with higher limits than the defaults: daily loss cap 5% (and never more than the £50 daily limit),
  weekly cap 10%, and one 0.01 lot allowed when it risks at most 1%. These are the ceilings you approved on
  2026-10-18. They are set in config/accounts.yaml under `risk_overrides`, apply to demo accounts only, and cannot be
  set higher there.
* If the account drops 8% below its high-water mark (the size-down stage), it goes back to the default limits by
  itself and stays there, restarts included. The trade journal records `limits_reverted`, and the engine state file
  shows `limits_reverted: true`.
* To go back to the demo limits, wait until the account is out of size-down (the dashboard shows the stage as
  normal), then **re-arm** on the dashboard as above. A re-arm while the account is still in size-down or halted is
  refused (`limits_reset_refused`); re-arm again once the stage is normal.
* Live and tiny-live accounts never use these limits.

### Adaptive risk limits (ADR 0031)

* On `icm-demo` the approved values above are **ceilings**: the nightly `limits_job` (23:05 UTC) sets the limits for
  the next day between the defaults (daily 2%, weekly 5%, smallest-trade exception off) and those ceilings, from the
  account's own demo trades. They rise one small step at a time (after 60 demo trades, 3 good days in a row and 10 new
  trades; never within 5 days of a cut), only at 00:00 UTC, and they drop at once on a 4% drawdown, 4 big losses in a
  row, the size-down stage or weak results. The smallest-trade exception starts at 1% for the first 60 such trades
  and switches off for good if they lose 10R in total.
* What you see: a Telegram FYI on every change ("Limit change (demo, icm-demo): ..."), with the old and new values in
  £ and %, the reason and the time. Nothing to approve. The engine state file shows the current values
  (`limits_current`; its reason starts with `adaptive:`).
* If `limits_controller:icm-demo` FAILs in health (no decision for over 26 h): the account trades the default limits,
  which is the safe side. Check the scheduler (`job:limits_job` in health, `python -m goldbot.db scheduler-status`);
  the next 23:05 run decides again. A run after midnight is not caught up; the limits wait for the next night.
* The 8% revert (above) still wins: limits go back to the defaults until you re-arm.
* To switch it off and trade the fixed ceilings again: set `risk: { adaptive_limits: false }` in the server's
  `config/settings.local.yaml` and restart the engine.
* Replay (validation only, never a tuning step):
  `python scripts/replay_limits.py --account icm-demo --from 2026-10-20 --to 2026-11-30 --state state --models models
  --data-root DIR` (the Parquet store) prints the decision each day would have had. It writes nothing. Each run is recorded in ADR
  0031's replay log. With `--data-root` it also measures each day's cost/model ratio from the store's Dukascopy bars, which
  end at the last weekly pull (`cost` and `bound` columns; the nightly job reads none since 2026-12-26); without it the header says the cost rule is inert (None).
* Since 2026-12-26 the job has no cost bars (ADR 0031 "Cost input removed 2026-12-26"): `cost_ratio_20d` is `null`, the
  row's problems name `no_cost_input` and every limit stays at the defaults. What follows applies once it has them again.
* The cost/model rule (BACKLOG 90): the nightly row's `cost_ratio_20d` is the account's measured cost over what the
  research labels charged at qualification (`cost_model`: settings priors), on its fills of the last 20 risk days
  (`cost_fills` measured, `cost_unmeasured` missing a part, `cost_pending` entered after the last weekly bar refresh). Above 1.25 the limits go to the floors, 1.10-1.25 one
  step down. `null` with fewer than 20 measured fills or more than 20% unmeasured (dq_event `cost_ratio_unmeasured`):
  the rule is then inert. Then check that the engine writes `exit_fills` and the dukascopy 15m bars are fresh
  (`cost_bars_stale`: no bar within 9 days; `cost_ratio_error`: the series failed, see the job log).
  `cost_ratio_bound` (also logged when fills are unmeasured) prices each unmeasured fill at the window's worst measured
  fill: how high the ratio could be. Reporting only; it never moves a limit. A bound above 1.25 while the ratio is
  `null` means the missing exit legs are worth chasing first.


### icm-demo learning host (ADR 0043 amendment 2026-10-26, ADR 0037 amendment 6)

* Since 2026-10-26 `icm-demo` is a second learning host: `probe_only: true`, the intraday and swing exploration arms,
  `max_positions: 18`. `icm-probe` keeps the scalp arms, the cost probes and the shadow book. Neither account trades a
  strategy, so the phase gate's paper clock gathers no new trades while this lasts; promotion evidence comes from the
  shadow book (account-independent).
* Rolling it out: deploy, restart `goldbot-engine@icm-demo` and `goldbot-engine@icm-probe`. Check `engine_icm-demo.json`
  shows `probe_only: true`, the dashboard lists both under the supervisor's probe engines (not in the combined limits),
  and the first `exploration:` decisions on icm-demo name only I/MB/MSA/W arms.
* **Re-role back to a strategy account** (Claude runs it; nothing here is the owner's except the TOTP of step 3):
  1. Trigger: the first promotion verdict (evaluator, H-61 "Promotion" step 5). Not before: the account has nothing
     to trade until then.
  2. On icm-demo set `exploration.enabled: false`, restart its engine, and wait until the account is flat (the
     exploration positions close at their own stop, target or hold; exits are never gated, nothing is closed by hand).
  3. While it is still `probe_only`: if the account is 8% or more below its high-water mark, wait for the demo roll
     (ADR 0049 D3, `goldbot/engine/demo_roll.py`; no owner input). At the next 00:00 UTC risk-day roll on a host in
     auto, on a terminal reporting demo, flat except the scheduled cost probe and below 12%, it resets the mark to the
     equity (journal `rotation`, a Telegram notice). A refused roll journals `rotation_refused` with its reason and is
     tried again at the next risk-day roll.
  4. Set `probe_only: false`, remove `max_positions` (both are refused at load off a probe host), and leave the
     intraday and swing arms either moved back to icm-probe or retired (no arm on two hosts).
  5. Open a new evidence epoch for icm-demo before any strategy fill counts: fills opened before the re-role date are
     quarantined in the limits evidence (`limits_job._quarantined`, today one global start in
     `research.promotion.EVIDENCE_START_UTC`: a per-account start is a code change, its own lane), and the phase
     gate's `paper_start` (`backtest_to_paper` in `state/phase_state.json`) is a phase-gate record: an owner-level
     decision, escalated with a recommendation, never edited here.
  6. Restart icm-demo's engine and check its engine file shows `probe_only: false` and entries come from the live
     agents again.
* **Growth test pyramid adds (GS1/GS1C `adds: 3`, ADR 0065; Claude runs it).** Deploy, then run the one-off repair
  once on the host that holds icm-demo's `aux.db`. Until this deploy every GS1/GS1C candidate was quarantined, so no
  refused leg was ever scored as a shadow fill:
  `sudo -n -u goldbot /opt/goldbot/.venv/bin/python scripts/unquarantine_growth_obs_2026_11_02.py --state-dir /opt/goldbot/state`
  (idempotent; it prints how many rows it released). Restart `goldbot-engine@icm-demo`. Check the journal shows one
  `exploration_pyramid` row each for GS1 and GS1C (the switch time the 11-07 read splits on). Rollback: drop `adds`
  from both arms and restart. Open groups keep every stop already moved and every exit; no new add goes out.
* **Demo learning limits and the learning class (ADR 0072, ADR 0061 amendment 2026-11-02; Claude runs it).** This
  applies on icm-demo, icm-probe and vantage-demo:
  - **What changes.** Pot £ budgets are off, the host cap is 24, the Friday cut flattens everything, news blackouts no
    longer refuse entries, and 15 learning arms run (docs/research/learning-2026-11-02.md).
  - **Deploy.** Then, before restarting, write the learning K rows once on the brain, under the registry lock and
    inside the 2026Q4 budget:
    `sudo -n -u goldbot /opt/goldbot/.venv/bin/python scripts/record_learning_k_rows.py --registry /opt/goldbot/state/research_registry.jsonl`.
    Run it with `--dry-run` first: it lists the 30 rows. It is idempotent. If the budget is short it raises and writes
    nothing: the learning arms then stay refused (fail closed), and the budget is the owner's decision.
  - **Restart** the three engines, but only after the deploy watcher has finished (`deploys.jsonl` shows the deploy's
    final line, at least 90 s after the switch). A manual restart inside that window reads as a crash and rolls the
    release back (docs/incidents/2026-11-15-manual-restart-rollback.md).
  - **Check:**
    - each engine file shows `max_positions` 24;
    - no `exploration_arm_unqualified` row names a learning arm;
    - an `exploration_learning_unread` row means the ledger read failed: learning entries are refused until it reads;
    - the first learning fills carry `evidence_class: learning` in `exploration_trades`.
  - **Retirements are journalled:** `exploration_arm_learning_read_due` at 300 admissible fills (hand the read to the
    evaluator), `exploration_arm_learning_loss_cap` and `exploration_arm_learning_expired`.
  - **Rollback.** To stop the learning class only, set `learning_max_open: 0` on each account and restart. To roll back
    the limits, see ADR 0072 "Consequences". Open positions keep every exit.

### Auto mode (entries without your click)

* By default every entry waits for your click (propose-and-approve). **Auto mode** means an entry that passes the
  RiskGate is placed without asking you. Every cap, stop and exit works exactly as before; only the click goes.
* **Demo accounts enter automatically** (ADR 0036, your 2026-10-18 instruction): `icm-demo` has `approval_mode: auto`
  in `config/accounts.yaml`, so its entries are placed without a click while the MT5 terminal reports a demo account.
  Telegram sends "Opened automatically (demo): ..." for each (information only, no buttons). Real-money accounts
  always wait for your click: `approval_mode: auto` on a live account stops the engine at start, and `/mode auto` or
  the dashboard never make a live account automatic. `/mode propose` also returns the demo account to asking you;
  the 12% kill switch and the 30-day window after a re-arm do too. To let the demo account enter automatically again
  after `/mode propose`: `/mode account` on Telegram, or "Use each account's setting" on the dashboard's entry-mode
  card (no code needed; real-money accounts keep asking you; ADR 0041).
* **Cost probes on demo** (ADR 0037): while `icm-demo` holds no position, the engine may open one 0.01-lot trade that
  copies a challenger's shadow entry, only to measure real costs (slippage, spread, latency, swap). One at a time,
  challengers taken in turn, never chosen by results; a real trade always comes first (an open probe is closed to make
  way). They pass the RiskGate and count toward the demo daily limit, but stop for the day once they have lost 20% of
  it (£10 of £50; `budget_share`) or less than 20% of it is left. Exits are automatic and no Telegram message is
  sent for them. In MT5 they show magic number base + 97 and a comment starting `cp-`. They never count as trades for the phase gate or the tournament: they are kept apart in
  `state\aux.db` (table `cost_probes`; the journal shows `cost_probe:` rows). To stop them: set
  `cost_probe: { enabled: false }` under `icm-demo` in `config/accounts.yaml` and restart the engine service;
  `/mode propose` or `/halt` stops them too. A live account with probes enabled refuses to load.
* **Moving probes to their own account `icm-probe`** (ADR 0037 amendment 4): probes then stop using icm-demo's £50
  day and the combined limits; icm-probe has its own £20 day and never sends a real trade. On the MT5 box, open the IC
  Markets GBP demo in its own terminal on its own box (`goldbot-mt5-probe`, `C:\MT5\ICMarkets\terminal64.exe`) with its bridge, and run
  `python -m goldbot.ops.accounts add icm-probe` (login, password and bridge keys go to the keyring, never the file).
  Then in `config/accounts.yaml`: under `icm-probe` set `enabled: true`; under `icm-demo` set `shadow_host: false` and
  `cost_probe: { enabled: false, ... }`; enable `goldbot-engine@icm-probe` and restart both engine services. Doing only the first edit makes every service
  refuse to load ("2 enabled accounts are the shadow host"). To go back, reverse the three lines.
* It is never switched on by itself. Telegram sends one message, "Auto mode can be enabled: evidence ...; reply
  /mode auto <TOTP>", only after at least 100 proposals you approved or rejected since the last mode change, with no
  RiskGate breach (no 8% size-down, no 12% kill switch) and no measurable difference between the outcomes of the
  trades you approved and the ones you rejected (your veto is not adding value). The message quotes the numbers.
* To switch on: `/mode auto 123456` with your current authenticator code (the dashboard one). It is refused if the
  evidence no longer holds or the code is wrong. Telegram deletes the message with the code.
* To switch off at any time: `/mode propose` (no code needed), or `/halt` to stop new entries altogether.
  `/mode account` (no code needed) hands entries back to each account's own setting: demo automatic, real money asks.
* It switches back to propose-and-approve on its own after a 12% kill switch, and stays propose for the 30 days after
  any re-arm. `/status` shows the current approval mode; every change is in `state\audit.jsonl`.

### Staff-agent reports

When `anthropic-api-key` is stored, the scheduler runs language-model staff agents. They read data only; none can
place, change or close a trade.

| Agent | When | Report about |
| --- | --- | --- |
| data steward | Mon-Fri 23:45 | data-quality events, scheduler job states |
| risk officer | Mon-Fri 23:45 | limits tripped, supervisor state, divergence from backtest |
| execution auditor | Mon-Fri 23:45 | slippage against the cost table, widened spreads, failed orders |
| macro and news analyst | Mon-Fri 06:30 | pre-session briefing from the calendar and headlines |
| journal coach | Saturday 13:00 | weekly trade review, value of your vetoes |
| improvement agent | Saturday 13:00 | weak spots; files hypotheses to `state\hypotheses.jsonl` |
| research analyst | Saturday 13:00 | runs up to two bounded trials on filed hypotheses and gives a verdict (promotes nothing) |

Each report arrives on Telegram, appears on the dashboard **Agents** tab, and is saved as
`state\agent_reports\<role>\<UTC time>.md`. Every run (cost, status) is logged in `state\aux.db` (table `agent_runs`)
and copied to `state\agent_runs.jsonl`.

### Where things live

| What | Where |
| --- | --- |
| Engine status (equity, drawdown stage, spread, blackout, pending) | `state\engine_icm-demo.json`, `state\engine_vantage-demo.json` |
| Supervisor heartbeat and combined limits | `state\supervisor.json` |
| Owner halt | `state\control.json` |
| Proposals and decisions | `state\approvals\pending\`, `state\approvals\decisions\`, `state\approvals\done\` |
| Cost tables (per account, nightly) | `state\costs_<account>.json` |
| Swap and commission read from the terminal | `state\broker_terms_<account>.json` (notes say why a value fell back to settings) |
| Account classifier | `state\classifier_<account>.json` |
| Scheduler job states | `state\aux.db` table `scheduler_jobs`; readable copy `state\scheduler.json` (also on the **Feeds** tab) |
| News feed health | `state\news_feeds.json` |
| Agent spend | `state\aux.db` table `agent_spend` (monthly; readable copy `state\agent_spend.json`), `state\news_spend.json` (headline scoring per day) |
| Telegram outbox (what was sent) | `state\aux.db` tables `outbox_sent`, `outbox_cursor` |
| Files as they were before the database took over | `state\pre-db\` (kept, never written again) |
| Population / league table | `state\population.json`, `state\agents.json` |
| Shadow records | `state\shadow_<model version>.json`; every candidate with its decision in `state\shadow_book.json` |
| Weekly recalibrations (before/after ECE) | `state\recalibration.jsonl`; also `recalibrations` in `models\registry.json` |
| Trained models and champions | `C:\goldbot\models\registry.json` |
| Trial registry | `state\research_registry.jsonl` |
| Monthly research summary | `state\research_<YYYY-MM>.md` |
| Dashboard users, invites, sessions and audit log | `state\aux.db` (SQLite; tables `users`, `invites`, `sessions`, `password_resets`, `recovery_codes`, `audit`; tokens and codes as hashes only). Latest audit entries: `python -c "import sqlite3; [print(b) for (b,) in sqlite3.connect('state/aux.db').execute('SELECT body FROM audit ORDER BY id DESC LIMIT 20')]"`. Logins survive an API restart or deploy (12 h sessions). `state\users.json` and `state\audit.jsonl` from before 2026-10-10 were imported once and are kept untouched as a backup; delete them only after a verified backup of aux.db. Copy aux.db (with its `-wal` file) only while `goldbot-api` is stopped: a plain copy of a live WAL database may be inconsistent. |
| Market data, ticks, fills, decisions journal, news, calendar | `C:\goldbot\data` (Parquet) |
| Phase gate | `state\phase_state.json` (section 5) |
| Service logs | `C:\goldbot\logs\<service>.log` / `.err` |

Back up the state folder and `config\` regularly; they are not in Git.

---

## 4. Checks after the first hour and the first day

**After the first hour**

1. **News feeds:** open `state\news_feeds.json`. Each feed shows `"ok": true` with an item count, or
   `"ok": false` with the error. Replace any failing URL in `config/settings.yaml` (`news.feeds`) and run
   `nssm restart goldbot-news`. A broken feed is skipped, never fatal.
2. **Feeds tab** on the dashboard, top table: each account should show terminal "connected", last tick under
   20 s, and a supervisor heartbeat under 60 s. A red row means one of these failed.
3. **Feeds tab**, "Scheduled jobs": every job should be listed with a "Next" time. "not run yet" is normal on
   day one (a new job waits for its first slot instead of firing at start). "scheduler silent" means
   `goldbot-scheduler` has not written its state for over 5 minutes: check `logs\goldbot-scheduler.err`.
4. **Telegram:** send `/status` to the bot; it should answer within seconds.
5. `.\.venv\Scripts\python -m goldbot.ops.accounts list`: demo accounts enabled, logins filled, passwords stored.

**After the first day (after 23:10 UTC on a weekday)**

1. **Cost tables:** `state\costs_icm-demo.json` and `state\costs_vantage-demo.json` exist. Until 50 real fills
   exist, slippage uses the prior from `costs.slippage_prior_usd`. Each table should carry `swap_long_usd_per_lot`
   and `swap_short_usd_per_lot` (the health check warns "no measured swap" otherwise; read the `notes` in
   `state\broker_terms_<account>.json` for the reason, e.g. a swap mode the conversion does not support). The
   commission becomes `"commission_measured": true` after the first closed demo position.
2. **Publish the measured costs for research** (nothing is committed to the repo). Once the swap is measured, set
   `costs.publish_release: true` in `config\settings.yaml` and restart `goldbot-scheduler`
   (`nssm restart goldbot-scheduler`). The `github-token` must be in the keyring
   (`python -m goldbot.ops.accounts set github-token`). From then on, every weekday right after `nightly_costs`, the
   scheduler uploads the IC Markets table as `costs_measured.json` to the GitHub release `costs-v1`. It holds costs
   only: spread, slippage, commission and swap per lot, with `measured_at` and, per field, "measured", "prior" or
   (slippage only) "mixed", and the tick, fill or lot count behind it. After 10 recorded broker-tick days
   (`tick_record`) it also carries `spread_profile`: the spread's median and p90 by UTC hour and session, aggregates
   only. It never holds an account id, login, balance or equity, or a single tick. The upload is refused, and
   nothing is published, while the swap or the spread is unmeasured. Fills are not needed: until a session has 50
   fills its slippage is published as the prior and labelled so, never as a measurement. On a GBP account the swap
   and commission are converted to USD at the terminal's own rate (the note in `broker_terms_<account>.json` names
   it). To publish at once, or to check the file first:

   ```powershell
   .\.venv\Scripts\python -m goldbot.ops.run publish-costs                  # upload now
   .\.venv\Scripts\python -m goldbot.ops.run publish-costs --out $env:TEMP\costs.json   # look, don't upload
   ```

   The research workflow (`research.yml`) downloads that asset when it exists and passes `--cost-table`, so the
   trial's net results use the broker's measured swap, commission and slippage. Without it, research charges the
   settings priors and the report's "cost source" line starts with "PRIORS ONLY". With publishing on, the health
   check `costs:published` warns when the table was never published or is older than 8 days; its reason includes
   the last refusal or upload error (also in `state\costs_published.json`).
3. **Scheduled jobs:** `nightly_costs`, `model_watch` and `agents_daily` show "ok"; `calendar_archive` shows
   "ok" after 06:10. A "failed" job shows its first error line in "Last error".
4. **Supervisor heartbeat:** `state\supervisor.json` has a current `ts`, `"halt": false` and an empty
   `stale_engines` list.
5. **Agent reports** arrived on Telegram and the **Agents** tab (only with `anthropic-api-key`).

---

## 5. Going live (demo -> tiny-live)

**Is the gate met? Ask the code first.** It evaluates every roadmap gate from the evidence and records nothing:

```powershell
.\.venv\Scripts\python -m goldbot.ops.run gates            # each gate MET / NOT MET, item by item, plus the stop rule
.\.venv\Scripts\python -m goldbot.ops.run gate-evidence chaos_drill --passed yes --detail "killed terminal mid-position, stops held"
.\.venv\Scripts\python -m goldbot.ops.run gate-evidence shuffle_auc --value 0.503   # also asof_violations, feed_mismatch_share
```

`gates` prints each item with its evidence and the threshold from `config/settings.yaml` `gates:` and writes
`state\gate_report.json`. The paper-to-tiny-live gate needs: the backtest-to-paper gate recorded, at least 150
closed demo trades since it, at least 182 days of paper, paper expectancy no more than 50% below the backtest's,
measured slippage within 30% of the modelled slippage, a passed chaos drill, and no single loss larger than the
weekly cap. Values marked `PROPOSED` in `settings.yaml` (the DSR bar, the "at chance" tolerance, feed agreement,
minimum days, trades per broker) must be signed off by you before the first paper trade; change them only before
that, never to pass a gate. The paper and live record is `state\closed_trades.jsonl`; until the engine writes it,
the paper and live items read "not met".

**`closed-trade record lost trades`** (health `stop_rule` FAILs, the broker reconciliation WARNs, dq_event `closed_trades_absent`):
an account's `closed_trades_<account>.jsonl` holds fewer trades up to a day than the broker ledger counted that day. Take the file from
the last backup that has the trades (`goldbot.ops.backup`, restored into an empty folder). With the engine stopped,
append its lines to the file in `state`: a position that is in it twice is counted once. It
clears only once the missing trades are back in the file; new closes never clear it. Until then the paper and live
gate items read from the record are not met.

**Stop rule.** `gates` and the health check `stop_rule` also evaluate the design's stop rule: after 18 months of
paper plus live, more than 500 pooled trades with the lower 90% confidence bound on expectancy still below zero, or
any single trade losing more than the weekly cap (5% of equity). A breach makes health FAIL with
`STOP RULE BREACHED`, which Telegram announces once. It **does not** halt, close or resize anything; the RiskGate's
caps and kill switch keep working as before. The design says the project stops: send `/halt` (or press Halt on the
dashboard) and review before doing anything else.
`stop_rule` also FAILs with `cannot be judged, closed-trade record incomplete (...)` when the record lost trades, has an
unreadable line, misses a close the broker ledger saw, belongs to an account no broker-ledger report ever counted (an
`aux.db` lost and made again, or a first trade before the next nightly `broker_ledger`), or `aux.db` cannot be read: the trade that breaches the rule may
be the missing one. That is not a breach: repair what the line names (above). Nothing is halted and exits keep running.

**Real-money limits (ADR 0106, in code, `goldbot/risk/real_money.py`).** On every live account, and on any account
whose terminal reports a real login, the RiskGate also applies the owner's limits beside the standing ones (the
stricter wins): 1 % a trade with its round trip, the rest of the day's 2 % per entry and a stop for the rest of the day
once two account reads reach 2 % (kept across restarts, cleared at 00:00 UTC), a halt at 15 % at the latest (12 %
first), and each order within 1 % of the instrument's reference daily volume (`config/data/adv_reference.yaml`; a
missing or stale figure refuses every real-money entry, `rm_volume_unknown`). An engine that starts on such an
account without them forces them on and winds down (entries refused, exits run): health
FAILs as `real_money_mismatch:<account>` with the reason and Telegram says so; fix the config before restarting.

**Withdraw from a real-money account only when it is flat, then re-arm.** A withdrawal on real money never lowers the
day, week or high-water marks (ADR 0042), so 2 % of the balance latches the day, 8 % sizes down, 12 % is a confirmed
halt that flattens the account and needs your TOTP re-arm, and 15 % refuses entries. Close every position first,
withdraw, then re-arm on the dashboard (or `/rearm`) so the mark starts from the new balance.

Live trading is locked in two independent places, and **both** must agree:

1. **The phase gate file** `C:\goldbot\state\phase_state.json` must list the gate `paper_to_tiny_live` in
   `gates_passed`. Without the file goldbot assumes `{"phase": 0, "gates_passed": []}`. Only
   `python -m goldbot.ops.run record-gate <gate> --evidence state\gate_report.json` writes this file (gates in
   order, with a timestamp and the evidence file's hash): you record the gate yourself, and the command
   refuses one that `gates` shows NOT MET. `unlock-live` evaluates the paper gate again, so an old record is not enough. Neither `gates` nor the health check ever records a gate. Do not create the file to "try live". The
   only key the unlock reads is `gates_passed`; the gate report reads `gate_log` timestamps for the phase clocks.
   The recorded form is:

   ```json
   {"phase": 3, "gates_passed": ["foundation_to_backtest", "backtest_to_paper", "paper_to_tiny_live"], "gate_log": [...]}
   ```

   (`phase` is informational; the code does not read it.)
2. **The account switch**, which only the typed phrase can turn on:

   ```powershell
   .\.venv\Scripts\python -m goldbot.ops.accounts add icm-live
   .\.venv\Scripts\python -m goldbot.ops.accounts unlock-live icm-live
   ```

   `unlock-live` asks you to type exactly `ENABLE LIVE icm-live`. It refuses while a row marked
   `blocks_live` in `config/findings.yaml` is not closed (it names the row), while a measured one of them has no pass
   stored in the last three days (the daily findings job writes it, so run the command on the brain), or if the gate is not in
   `phase_state.json` ("refused: the paper -> tiny-live gate has not passed") or if the phrase differs in any
   character ("refused: confirmation phrase mismatch"). On success it sets `enabled: true` for that account in
   `config/accounts.yaml`. The same applies to `vantage-live` with `ENABLE LIVE vantage-live`.

Even if someone edits `enabled: true` by hand, goldbot will not return a live account while the gate file does
not list `paper_to_tiny_live`, and a live engine refuses to start ("live account not unlocked by the phase gate").
Once that gate is recorded, a hand edit is not checked against the `blocks_live` rows (finding
`LIVE-START-PREREQ-RECHECK`): use `unlock-live` only.

**What the current code does not do yet for live** (each needs a code change through CI before the first live
trade, not a manual workaround):

* The bootstrap script installs and registers only the two demo terminals and engines. There is no live
  terminal at `C:\MT5\ICMarkets-Live` / `C:\MT5\Vantage-Live` (the paths in `config/accounts.yaml`) and no
  `goldbot-engine-*` service for `icm-live` / `vantage-live`.
* The daily and weekly loss caps (per account and the supervisor's combined ones) count from the equity when
  the engine started; they are not reset at the 00:00 UTC risk day or at the start of the week.

---

## 6. Troubleshooting

### Engines are running but block every entry

The engine journals every blocked candidate in the `decisions` table as `gate:<reasons>`; the risk officer's
nightly report explains them. `goldbot run health` shows the dashboard's banner for each enabled account on its
`entry_status:<account>` line (same builder as the dashboard and `/status`): ok while open or waiting (market closed,
a blackout, a cap that resets), WARN when only your halt blocks, FAIL for any other block. The dashboard, `/status`
and health show enabled accounts only (`config/accounts.yaml`): a disabled account's leftover
`state/engine_<account>.json` is ignored there, but the supervisor still reads it, so move it aside (e.g. to
`state/retired/`) once that account holds no open position.

Switching an account off: set `enabled: false` in `config/accounts.yaml` and restart its engine. With nothing of its
own open the engine refuses (`refusing to start <account>: enabled: false ...` in the journal, exit code 78, never
restarted: `RestartPreventExitStatus=78`, NSSM `AppExit 78 Exit`); with positions open it winds down
(`account_disabled` below) and refuses at the next restart once flat. Also run
`sudo systemctl disable goldbot-engine@<account>`: a deploy restarts every systemd-enabled engine unit and reports a
refused one as not started. A live account starts only when it is enabled and the paper -> tiny-live gate is recorded;
otherwise it refuses the same way, even with positions open.

The reasons (from `goldbot/risk/gate.py`) and what to do:

| Reason | Meaning | What to do |
| --- | --- | --- |
| `owner_halt` | You or an approver halted (`state\control.json`). An unreadable `control.json` also counts as halted. | Re-arm on the dashboard (owner + authenticator code). |
| `account_disabled` | The account is `enabled: false` in `config/accounts.yaml` but its engine had positions of its own open when it started, so it only winds down: no new entry, every exit (stop, target, time exit, Friday cut) runs as usual. The dashboard and health hide disabled accounts; the engine journal says `winding down`. | Nothing. Once flat, restart the engine (`sudo systemctl restart goldbot-engine@<account>`): it then refuses with exit code 78 and stays stopped. To trade again set `enabled: true` and restart. |
| `supervisor_halt` | The supervisor halted on combined limits (`combined_daily_cap`, `combined_weekly_cap`, `combined_drawdown_halt` in `state\supervisor.json`), **or** its heartbeat is missing/older than 60 s, or `supervisor.json` is unreadable. | Check `nssm status goldbot-supervisor` and the Feeds tab heartbeat; restart it if stopped. For a cap halt see the `daily_cap` row. |
| `drawdown_halt` | This account's equity fell 12% below its high-water mark. | Investigate before anything else. The dashboard Re-arm clears only the owner halt; the code has no command that clears this stage (an engine restart resets it, because the stage is kept in memory). |
| `news_blackout` | Within 15 min before to 30 min after a tier-1 event (CPI, NFP, FOMC, PCE), or 30 min after a high-relevance news shock. The active event is in `state\engine_<account>.json` under `blackout`. | Wait. If it never clears, check `calendar_archive` on the Feeds tab. |
| `stale_data` | The last tick is older than 20 s (either way: a tick stamped in the future counts too). | Check the MT5 terminal is open, logged in and connected; the Feeds tab shows "Last tick". |
| `tick_from_future` | The last tick is stamped more than 10 s ahead of this server's clock: wrong `server_tz` in a DST gap week, or a host or broker clock fault. | See "Server clock (US-EU DST gap weeks)" below. |
| `tick_error` | Processing a tick raised (a terminal or bridge fault, a full disk, a bug). The engine logs it (first of each type, then once a minute with a count) and carries on; exits run before anything that writes files or reads the account. Health fails `engine:<account>` while it blocks, and warns on Telegram (`tick_errors:<account>`) for 15 minutes after an error or when one happened since the previous health run. Clears when a whole decision bar closes with no error. | Read the engine log (`journalctl -u goldbot-engine@<account>` on the brain); if it repeats, restart the engine. Exits keep running. |
| `server_clock_mismatch` | The broker's measured UTC offset differs from `server_tz` by more than 5 min while gold trades (`server_clock` in `engine_<account>.json`). Clears after 60 s of agreeing ticks. | See "Server clock (US-EU DST gap weeks)" below. |
| `bridge_incompatible` | The MT5 bridge runs older or different code than the brain: it lacks a method the brain calls (e.g. `loss_per_lot`), the protocol versions do not meet each other's `min_compatible`, it converts with another (or an invalid) `server_tz`, or it does not report these at all (a bridge from before this check); also while the engine has not confirmed the bridge (`unchecked`: starting, never reached, or last confirmed over 5 min ago). Checked at engine start and every 60 s off the tick loop; `bridge_compat` in `engine_<account>.json` names what is missing. Exits are unaffected. | See "Bridge compatibility" below. |
| `terminal_account_changed` | The MT5 terminal is logged in to another account than this engine's (login, server, demo vs real, currency or margin mode differ: the same check as at engine start, run again on every account read and every reconciliation). Nothing is read from the other account: no position is adopted, no trade is recorded closed, its equity is not used; `positions_unreadable` counts up, health `engine:<account>` FAILs and Telegram says so once. Open trades keep their stops and targets at the broker; closes already decided keep being sent. | Log the terminal back in to this account (VNC on the MT5 box). The next read clears it; entries resume after a minute of healthy data and Telegram says the terminal is back. |
| `market_closed` | The broker's session table (read once per server day; static hours if the read fails) says the market is closed, e.g. a holiday early close. | Wait for the reopen; `session_source` in `engine_<account>.json` says whether the broker's own hours are used. |
| `spread_too_wide` | Spread above 45 points ($0.45). | Usually rollover or news; wait. |
| `max_positions` | Two positions already open on this account. | Normal. |
| `daily_cap` / `weekly_cap` | This account lost 2% / 5% from its equity at the start of the risk day (00:00 UTC) / risk week (Sunday 00:00 UTC). | It clears by itself at the next boundary (`new_day`, goldbot/risk/gate.py:534); a restart does not clear it. Review the losses. |
| `negative_ev`, `target_below_cost_floor` | After costs the trade has no edge, or the target is below 2.5x the round-trip cost. | Normal filtering; check the cost table if it happens to every candidate. |
| `min_lot_exceeds_risk`, `margin_level_floor` | Minimum lot would risk too much, or margin level would fall below 300%. | Account too small for the stop; normal on small demos. On a small demo, 15m needs the minimum-lot exception: `risk: { min_lot_risk_cap: 0.01 }` in `config\settings.local.yaml` (never applies in tiny-live). |
| `fx_conversion_unavailable` | The account is not in USD and the terminal gave no USD -> account-currency conversion (`order_calc_profit` / tick value), or the terminal's symbol info was unreadable. | Check the terminal is logged in and XAUUSD is in Market Watch; entries resume when it answers. Exits are unaffected. |
| `daily_loss_limit_abs` | Today's loss plus this trade's full stop risk would exceed min(2% of the day-start equity, the account's `daily_loss_limit_abs` in `config\accounts.yaml`, e.g. £50 on icm-demo). Equal is allowed; the supervisor halts once the combined loss reaches the limit. | Normal; clears at 00:00 UTC. `engine_<account>.json` shows `daily_loss_limit` and `daily_loss_remaining`. |
| `supervisor_halt` with `mixed_account_currencies` | Running engines report different deposit currencies (e.g. GBP and USD); equities are never summed across currencies. Health names the files. | Stop the engine that should not run (or delete its leftover `engine_<account>.json`), see "Currency rollout" below. |
| `supervisor_halt` with `engine_startup_refused` | An engine's start failed (a refused terminal account, e.g. a bridge older than protocol v4, or an unreadable positions read): its `engine_<account>.json` carries `startup_error`, and its last-known exposure still counts. The `engine:<account>` health line names the cause. | Fix the cause and restart that engine (its first state write clears the halt), or retire that account: stop its engine (`sudo systemctl disable --now goldbot-engine@<account>`) and move `state/engine_<account>.json` aside (e.g. to `state/retired/`), only once it holds no open position. |
| `supervisor_heartbeat_future` | `supervisor.json` is stamped more than 5 s ahead of this server's clock (a clock step, a bad write, or a state backup restored from a box whose clock ran fast). It can no longer prove the supervisor is alive, so entries stop; a `ts` that is not a number reads as `supervisor_state_unreadable`. Health fails the `supervisor` line with how far ahead. | Check the host clock (`chronyc tracking` on the brain; preflight's `time_sync` line), then restart the supervisor service: its next write clears it. |
| `supervisor_halt` with `engine_heartbeat_future` | An `engine_<account>.json` is stamped more than 5 s ahead of the supervisor's clock: entries stop on every account. Health names the file on the `supervisor` line and fails that `engine:<account>` line. | Check the host clock, then restart that engine (its next state write clears the halt), or move a leftover file aside if that engine no longer runs. |
| `data_quality_error` | Reserved; the engine does not set it today. | - |

### A second engine of one account is refused (`duplicate_engine:<account>`)

From ADR 0091, one engine per account writes its minutes. At start the engine takes an exclusive flock on
`state/.engine-writer-<account>.lock` (before any bridge connection) and writes its pid into that file. While another
engine of the same account holds the lock, a new start is refused:
- the journal says `refusing to start <account>: another engine of <account> holds its writer lock (pid N)`;
- the process exits 75 and systemd restarts it every 10 s until the holder ends;
- health WARNs `duplicate_engine:<account>`, names the pid and tells you once.

The running engine trades on. Its `engine_<account>.json` is not touched and no account is halted.

To fix it, find the duplicate (`ps -fp N`; a manual `python -m goldbot.ops.run engine <account>`, or a second unit)
and stop the one you do not want. If the holder is a hung process, `kill -9 N` releases the lock: the kernel frees a
flock when its holder dies, and the next restart takes it. The WARN clears 10 min after the last refusal.

Hosts without flock (the Windows VPS under NSSM) never refuse a start. Their engines start with `writer_lock: false`
in their `engine_boot` dq event. Their minutes are unproven, so the nightly discovered-arm read voids those
accounts' decisions (`unproven_writer`).

If the refusals run for more than an hour, health raises a second WARN, `duplicate_engine_1h:<account>`, and tells
you again. Check that the holder is the engine you want trading.

**Deploying the release with ADR 0091.** Restart every engine on a host together; on the brain that is
`sudo systemctl restart 'goldbot-engine@*'`. A warm start reads the broker's legacy key with no cut-over bound, and
the account's own copy of a minute wins (`engine/history.py` `_store_reader`). If one icm engine still ran the old
release, it would keep writing the shared legacy key, and the new engine would read that engine's minutes under its
own.

Rollback is whole-release only: revert both commits (the engine side and the readers), never `books.live_key`
alone. Engines writing the legacy key again after a locked `engine_boot` exists would have their new minutes
dropped by the readers, which take legacy minutes only before that start.

`scripts/quarantine_tz_ticks_2026_10_26.py` is retired. It refuses to run once icm-demo or icm-probe has a locked
`engine_boot`, because it writes the legacy key.

### Every close refused history_gap

`WARN history_gap:<account>` (told on Telegram): over the last 6 h the account's agents were refused `history_gap:<tf>`
at every decision close and decided nothing else, while `engine_<account>.json` publishes a hole under `history_gap`
(its `from`/`to`/`open_min`). No specialist entry happens on that account until it clears. The engine re-fills a hole
from the broker every 30 min (`history_backfill` shows the cut-over and the fill). A hole after the cut-over is filled
from the broker's minutes; one before it that the release lacks moves the cut-over back to the hole (journal:
`history: cut-over moved back from ... to ...`), when the broker's 1m bars reach back to it and it is within
`backfill_max_days` (30). Read only: `sudo journalctl -u goldbot-engine@<account> | grep history`. If the warning
stays: the broker bars do not reach the hole (older than 30 days, or a terminal with a short chart history) or the
release lacks a span the broker never had. Re-fetch that release month (`data-dukascopy`, input `months`) so the
store's release fills it (`reload_release` picks it up without a restart); otherwise it clears when the hole ages out
of the window (about 62 trading days). Incident 2026-10-26..11-03: vantage-demo, release hole 10-09 20:57 -> 10-12
00:00 before its 10-19 cut-over, zero specialist orders for eight days.

### Entries refused history_read or history_short

`FAIL engine:<account>` naming `history_read` or `history_short` (backlog 155, engine/history.py). Every entry is
refused (RiskGate `data_quality_error`; specialist closes journalled `history_read:<tf>` / `history_short:<tf>`).
Exits, stops, time exits and the kill switch run as normal. `history_read`: the store read of the engine's 1m history
raised (`history_backfill.read_error` in `engine_<account>.json` names the exception; the first one is in the journal
with its traceback: `sudo journalctl -u goldbot-engine@<account> | grep "history:"`). A library upgrade (duckdb 2.0,
backlog 156), a corrupt part file or an unreadable data root are the usual causes. `QuarantineReadError` means
`bars_quarantine` is the table that does not read. One broken file of any account refuses entries on every engine that
reads this store; the engine keeps its bars and runs its exits. The log line names the file. Restore that file from a
backup, never delete it: a deleted file names nothing, so the engine would read the minutes it quarantined.
Fix the store; the engine reads it
again every 30 min and lifts the refusal by itself, no restart needed. `history_short`: the warm start loaded fewer
1m bars than `engine.warm_start_min_bars` (28 800; `history_backfill.read_short` shows bars and min). The data root
is usually not synced (a re-host, a missed release sync). It lifts once the window holds the minimum, from the broker
fill, a re-read of the store or live minutes.

### Entry silence on a demo account

`WARN entry_silence:<account>` (told on Telegram, at most once per account per UTC day; goldbot/ops/entry_silence.py).
It covers the demo exploring accounts, not the weekend lane. The reason says which of two conditions holds:

* **"no exploration arm may enter while the market is open"**: every configured arm is refused. The reason counts the
  arms by why: spec retired, unqualified, retired at its stop, timeframe dark, no learning slot, replay only (a
  `control_mode: replay_only` row records and never sends), cohort ended / cohort not started (a learning-cohort member
  outside its `since..until`), control without an active arm, `thin_cell_complete` or `thin_controls`. The engines
  and the RiskGate are fine. The account has no supply left for today. This is incident 2026-11-09: vantage-demo had
  every gold arm retired and its thin controls spent by 09:10, then 9.5 h with no entry.
* **"no exploration fill for N h of London/New York market time"**: arms may enter, but none filled for 4 h of
  London/NY market time. A minute counts only when the engine's own budget would still admit an enterable arm: a
  spent segment (rolled forward), day, 1m/5m `scalp_day_cap` or thin share is silence by design. Asia never counts.

**Focus (owner directive 2026-12-15, box-learn-v1 only).** From 2026-12-15 an account whose every configured arm is
off by a recorded decision (spec retired, not run, a replay_only row, or a learning row waiting for its K booking or
for its `since` day) reads OK "no armed strategy (focus
2026-12-15: ...)": silent by decision, not a fault. One arm that may enter, or one refused for any other reason
(unqualified, demoted at load, timeframe dark, no learning slot), and the account is judged by the two conditions
above. After the review date (`FOCUS.review_by` in goldbot/ops/entry_silence.py, 2027-01-15) the same state WARNs:
arm box-learn-v1 on demo, or record a new date there with its reason.

An OK line "N once-a-day arm(s) decided today (...)" is a spent day, not missing supply: a once-a-day arm (a
`clock_hold` rule such as GD1D, a 1d/1w timeframe) that has a candidate or a fill on the account today decides again
tomorrow (SRE 2026-12-10: replay-only rows, ended cohort members and a decided daily arm were counted as "may enter",
and the check warned falsely two days running).

Recovery (read-only first, from the brain; the query prints today's candidates by arm and outcome, the blocked reason
or `taken`):

```
sudo -u goldbot /opt/goldbot/.venv/bin/python -c "import sqlite3,sys,time; d=int(time.time()//86400*86400*1e9); c=sqlite3.connect('file:/opt/goldbot/state/aux.db?mode=ro',uri=True); [print(*r) for r in c.execute(\"SELECT arm_id, COALESCE(blocked_reason, 'taken'), COUNT(*) FROM exploration_obs WHERE account_id=? AND decision_ns>=? GROUP BY 1,2 ORDER BY 3 DESC\",(sys.argv[1],d))]" <account>
```

1. **No supply.** No restart helps. Volume comes back only with new enterable arms: research-director and PD
   (volume-drop diagnosis 2026-11-09, fix 1). Do not reopen retired arms. Do not raise `thin_control_fills` or
   `thin_control_share` either: both are quant rulings. If the count says `retired at its stop` for an arm you did not
   expect, read `exploration_arm_status` (the daily review wrote it). If it says `unqualified` for every arm, run
   `python -m goldbot.ops.run health` and read the `qualification` line: a registry file missing on the brain refuses
   every learning arm.
2. **Silence with arms enterable.** The query shows why the signals went nowhere:
   * `stale`: the pass budget is starved (fix 3/4 of the diagnosis). Check `pass budget 5.0 s spent` in
     `journalctl -u goldbot-engine@<account>`.
   * `session_entries` / `hourly_entries` / `scalp_day_cap`: the budget, by design.
   * `window_0207`, `control_thinned`: by design.
   * `global_cap`, `probe_slot` or `pot_slots`: open positions hold the slots. Check `open_risk:<account>`.
   * `not_auto`: auto entry is off. See "Auto mode".
   * No rows at all: no signal reached the queue. Check `engine:<account>`, `engine_loop:<account>` and
     `symbols:<account>` (stale feeds or terms), then `journalctl -u goldbot-engine@<account> -n 200`.
3. It clears by itself when the next UTC day starts with supply, or once a market-closed day passes. A silent run
   stays the longest of the day, so a fill after it does not clear the warning that day.

### Deploy refused: account validators failed

A brain deploy is refused with "account validators failed with the target code (...)", and the record says
`previous checkout kept, nothing restarted`. Before anything moves or restarts, goldbot-deploy runs
`load_accounts()` and `exploration.config_for` for every enabled account, from the target's code, as the service
user. A failure means the target's engines would refuse to start, and they would then run none of their
engine-managed exits: the time barrier, the Friday cut, orphan handling. The running engines stay up and the
checkout stays where it was. The message names the check and the account, for example "load_accounts: ValueError:
config/accounts.yaml: ..." or "config_for icm-probe: ...". Fix config/accounts.yaml or the arm rows on main, let CI
pass, and deploy again. "note: account validators not checked" means the target predates the validators, or its
dependencies changed. The deploy then goes ahead, and the 90 s check and its rollback decide.

### Settings refuse to load: a day anchor

A deploy is refused with "settings.local.yaml does not validate with the target code (keys: risk_day_anchor)" (or
`feature_day_anchor`), and `--drop-unknown-local-keys` does not fix it (the key is known, its value is invalid). A
service started on such a file fails at start; its log shows one of:

```
risk_day_anchor
  Value error, risk_day_anchor is fixed at UTC 00:00 (got <tz> <time>): the loss caps reset at 00:00 UTC in code (timeutil.risk_day) and this setting cannot move that. Delete risk_day_anchor from config/settings.local.yaml.
```

```
feature_day_anchor
  Value error, feature_day_anchor is fixed at America/New_York 13:30 (got <tz> <time>): daily bars and features close at 13:30 New York in code (timeutil.feature_day) and this setting cannot move that. Delete feature_day_anchor from config/settings.local.yaml.
```

`<tz> <time>` is the value the server set. These two days are fixed in code (BACKLOG 57): a different value never
moved the loss-cap reset or the daily bar, it only looked as if it did, so it is now refused. **Fix:** on whichever host refused
(the brain, or the mt5 host, which runs the same check under ROLE=mt5 with ROOT=/opt/goldbot), delete the named key
(the `risk_day_anchor:` or `feature_day_anchor:` line, and its indented `tz:`/`time:` lines, if any) from
`config/settings.local.yaml` (`sudo -u goldbot nano /opt/goldbot/config/settings.local.yaml`), then re-run the deploy
(or, if a service failed at start, restart it). Do not edit `config/settings.yaml`. Moving the risk day (for example to the 22:00 UTC roll) is a code change with a
trading-safety review, not a setting.

### Telegram is silent

1. `nssm status goldbot-telegram`; read `logs\goldbot-telegram.err`.
2. "no telegram-bot-token in the keyring" -> store it (section 2.3), and check the services' Windows user (the
   box in section 2.3).
3. "settings.yaml telegram.allowed_user_ids is empty" -> section 2.4.
4. "command from non-owner <id> ignored" -> the id in `allowed_user_ids` is not yours.
5. You never pressed **Start** in the bot chat (section 2.8).
6. Reports only: staff agents need `anthropic-api-key`; the first start does not replay old reports.

### No proposals at all

Usually there is nothing wrong. An engine proposes an entry for an agent only when **all** of these hold:

1. The agent has a **champion** model in `models\registry.json`. Champions appear only through the gates: the
   Saturday retrain makes a challenger, it shadow-trades for at least 4 weeks **and** 40 trades, and is promoted
   only if shadow Sharpe > 1.0 (ADR 0106; was 0.8) and within 0.5 of backtest, hit rate within one standard error,
   drawdown under 1.5x backtest, and (ADR 0106) it beats the live model paired by session day over 30-60 days after
   costs on as-if real-money sizing (`goldbot/research/promotion.py`). Until the Saturday job supplies those reads,
   a challenger waits and then expires. With no champion the engine never proposes for that agent.
2. The agent is **live** in the population (the Saturday `tournament` promotes from shadow to live only after
   at least 60 shadow trades and a deflated-Sharpe gate). See the **Agents** tab.
3. A candidate fires on a completed bar, the probability clears breakeven plus 2 points after costs, and the
   RiskGate allows it (table above).

As of the last research reports (GitHub issues `research: <family>`), no family has shown an edge at its default
settings, so expect no proposals until research finds one. Check the Saturday jobs on the Feeds tab
(`saturday_retrain`, `tournament`) and `state\agents.json` to see where each agent stands.

### A CI failure issue appeared (label `ci`)

CI opens one issue per failed push, titled `CI failure on <commit> (<failed jobs>)`, with the tail of each failed
job's output (Claude sandboxes cannot download Actions logs, so this issue is what they read). Failures on pull
requests show on the pull request instead. Nothing on the VPS changes because of a CI failure; just do not
`git pull` that commit onto the VPS. Hand the issue to a Claude session, or re-run CI from the Actions tab if it
was a network blip.

Issues labelled `ci` and `data` (`data-dukascopy failure for <year>`) mean a bar download failed; the next
Saturday run or a manual run of `data-dukascopy` retries it.

### Missing days in data-v1: targeted refetch (`data-dukascopy`, input `months`)

A month can clear the 15,000-bar check and still have lost whole weekdays (the day-by-day table on the
`data coverage <year>` issue, from `scripts/check_coverage.py`, lists them). Neither the Saturday run nor
`retry_flagged` downloads such a month again. Refetch exactly the affected months with one dispatch:

```
gh workflow run data-dukascopy.yml --ref main -f months=2024-01,2024-06,2026-04
```

(or Actions -> data-dukascopy -> Run workflow, field `months`). What it does:

- `months` is comma-separated `YYYY-MM`, 2010-01 up to the current month, at most 24 per dispatch. Anything else
  fails the `plan` job before any download (`scripts/dukascopy_months.py`). `from_year`/`to_year` are ignored, and
  `full_refresh` or `retry_flagged` ticked together with `months` is refused.
- One `build-year` job per year in the list (two at a time). Each downloads only its listed months, flagged or
  not, and keeps every other month exactly as published. If the year has no published file, the job refuses
  and downloads nothing, so a year never loses its unlisted months.
- Each listed month is merged day by day (`merge_never_shrink`): a day is replaced only by one with more bars,
  or by an unflagged copy of a bid/ask-imputed day with the same number of bars. A throttled download can add
  or repair days; it never removes one.
- Cost: about 1-2 runner-minutes a month when Dukascopy answers, plus about 3 minutes per year job. When it
  throttles, up to about 80 minutes a month; a year job stops at 340 minutes and then publishes nothing
  (the published file stays as it was). If a year job times out, dispatch that year's months again in
  lists of 4 or fewer.

Afterwards, check the `data coverage <year>` issues: the day-by-day section should no longer list the repaired
days. A day that is still missing after two refetches is a gap in Dukascopy's archive; it stays listed
on the issue and is not imputed.

### Weekly Dukascopy pull (`goldbot-dukascopy-pull.timer` on the brain; health `bars:dukascopy`; ADR 0118)

The brain pulls the Dukascopy XAUUSD 1m bars itself every Saturday at 04:20 UTC. `scripts/dukascopy_pull.py`
rebuilds the current year with `scripts/dukascopy_year.py` (complete months kept, archive only, a 1 s pause before each
request, backoff on HTTP 429/503) and delivers the file into `/opt/goldbot/data/_inbox/bars` and
`/opt/goldbot/data/_raw/bars` (which `research.discovery.bars_path` reads), each with a `.sha256` sidecar and a
`MANIFEST.jsonl` line. A build that would shrink a copy is refused, and the old file stays. The 06:00 `saturday_retrain`
loads the inbox: it runs quality checks on the new minutes, moves error rows to `bars_quarantine` and writes events
plus an `ingest` row to `dq_events`. The pull touches no service. Nothing for you to do.

Install or update (Claude). Use root's own clone of the deployed commit `<SHA>` (the 40-character commit
`goldbot-deploy` last recorded in `/var/lib/goldbot-deploy/deploys.jsonl`). Never install from `/opt/goldbot`.
```
sudo env S=<SHA> bash -c 'set -e; [[ $S =~ ^[0-9a-f]{40}$ ]]; d=$(mktemp -d /root/goldbot-ops.XXXXXX); trap "rm -rf -- \"$d\"" EXIT; git clone -q --filter=blob:none --no-checkout https://github.com/engraamirkhan/goldbot.git "$d/r"; git -C "$d/r" merge-base --is-ancestor "$S" origin/main; git -C "$d/r" checkout -q --detach "$S"; for u in goldbot-dukascopy-pull.service goldbot-dukascopy-pull.timer; do install -m 644 -o root -g root "$d/r/goldbot/ops/linux/systemd/$u" /etc/systemd/system/; done; systemctl daemon-reload' && sudo systemctl enable --now goldbot-dukascopy-pull.timer
```
The unit runs `/opt/goldbot/scripts/dukascopy_pull.py`, so the deployed commit must contain it. Re-run the line when a
release changes either unit, because the installed units are copies.

Check: `systemctl list-timers goldbot-dukascopy-pull.timer` shows the next Saturday. After a run, `journalctl -u
goldbot-dukascopy-pull -n 20` ends with one `{"dukascopy_pull": {... "action": "delivered" | "unchanged"}}` line per
year. `goldbot run health` shows `bars:dukascopy` ok.

Run once now, for a backfill or after a missed Saturday: `sudo systemctl start goldbot-dukascopy-pull`. It is
idempotent, and an unchanged file is skipped. The store then loads at the next Saturday retrain. To load sooner, as
the goldbot user, run `load_into_store(Store('/opt/goldbot/data'), local_bar_files(store))`
(`goldbot.data.release`). That is the retrain's own bar step. `run-job saturday_retrain` is refused by design.

`bars:dukascopy` WARN, told on Telegram once per incident (newest store or `bars_path` bar older than 8.5 days plus a day per closure weekday): the line names the last weekly probe and the quant ruling that nothing kept needs bars after
2026-12-01 before 2027-01-15. For more, read the journal. `action: throttled`
means the one-file probe before the build was refused (HTTP 403/429/503, 2026-12-09: the datafeed answers the brain
with 429): nothing was built or changed; ADR 0118 amendment 2026-12-09 has the fallback (requester-pays bucket, an
owner spend decision). `--no-probe` skips the probe for a manual run. `action: refused` means
the build had fewer bars than the inbox, usually throttling. Start the unit again later. HTTP 429 lines that persist
across runs mean Dukascopy throttles the brain's IP: the fallback is ADR 0048's paid bucket, an owner decision.
`build_failed` with `not_ready` in a year's first days is normal. A slow run (an hour or more for one month) with
HTTP 503 lines is the datafeed throttling. It finishes inside the 3 h limit.

Rollback: `sudo systemctl disable --now goldbot-dukascopy-pull.timer`. Delivered files stay. The previous file's sha256
is in `MANIFEST.jsonl`, and the Mac's `raw/` keeps the 2026-11-07 copy.

Single copy (pending): set `research.discovery.bars_path: /opt/goldbot/data/_inbox/bars` in `settings.local.yaml` at
the next deploy (a scheduler restart reads it), then drop `--mirror` from the unit.

### US calendar: a type refused for mass cancellations

A `data-us-calendar failure` issue whose report says `REFUSED for this run (would cancel more future events than
allowed ...)` means one download would have cancelled more than 2 future events of one type. That is usually a
truncated download. It can also be a real schedule change, such as a shutdown or an agency moving a series. Nothing
is lost: the type's published rows are kept and its `last_ok` does not move.

1. **Verify the cancellations against the agency's own schedule** (BLS, Census, BEA, DOL or the Fed). Check that the
   listed dates really were cancelled or moved. If the next run's download is complete again, do nothing more.
2. **If the change is real, record it.** Either:
   - **Hand-check it (preferred).** Add each cancelled date to `MANUAL_EVENTS` in `goldbot/data/us_calendar.py`,
     with its event type, original date, cancellation time and source, in a reviewed PR. The next run then keeps
     history and records the cancellation exactly.
   - **Or apply it once.** Run the workflow once with `--allow-cancellations TYPE`: either a one-off
     `workflow_dispatch` edit, or locally with
     `python scripts/us_calendar_data.py --existing prev/us_calendar.parquet --allow-cancellations TYPE`, then upload
     the file. Every use is written to the step summary as an `AUDIT:` line naming the type and the number of
     cancellations. Never leave the flag in the scheduled run.

### Health check

`python -m goldbot.ops.run health` lists every check (settings, secrets present, disk, supervisor heartbeat, halt,
phase gates, each engine's state, stage and data quality, risk state, scheduler jobs, cost tables, news feeds,
agent spend, stuck approvals, backup age, the restore drill and each account's measured server clock offset) as ok / warn / fail with a one-line reason, and exits 1 on any fail. `--json`,
`--out FILE`, `--baseline FILE` (fail only on new fails) and `--static` (no running services needed) exist for the
update script. The Telegram service runs the same checks every minute and messages you when a check turns fail
and when it recovers (needs `telegram.allowed_user_ids` and the Telegram service running; the `alerts` check shows
when that loop has stopped). When the whole brain is down, the outside dead man's switch tells you instead ("Outside
alert" below; the `deadman` check says whether it is set).

### Running a one-off script on the brain

Two rules (incident 2026-12-01, docs/incidents/2026-12-01-foreign-scratchpad-script-on-brain.md):
1. A one-off script reaches the brain only on stdin, from a directory made for this task, with its sha256 printed
   and checked before it runs. No scp, and no file left in /tmp.
   - Print the hash on the Mac with `shasum -a 256 <task-dir>/x.py`. Check it against the hash of the file you
     just wrote: the Write tool's content, or a `shasum` taken straight after writing.
   - Only if the hashes match, run it:
     `ssh -F ~/.ssh/goldbot.conf -o BatchMode=yes goldbot-brain "sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python -'" < <task-dir>/x.py`
     (no `-n`: stdin carries the script).
   - A read-only measurement opens SQLite with `?mode=ro`.
2. Never upload or run a file you did not write in this task. A shared scratchpad holds other sessions' files under
   the same short names. A write that was refused or failed leaves the old file in place, so check the hash after
   every write, not only once.

### Checkout drift (health `checkout_drift`, told on Telegram)

`checkout_drift` WARNs when the deployed checkout has tracked changes, or when HEAD is not the sha goldbot-deploy last
recorded as running in `state/deploys.jsonl`. Untracked files do not count, with one exception: a stray data file in
the checkout root (an untracked `*.parquet`, or a file named `<stdout>`) WARNs even though .gitignore hides it. It
never FAILs.

Two cases where it does not compare HEAD:
* after a `failed` deploy record, because `deploy` FAILs on that already;
* inside goldbot-deploy's own window. A manual alert window does not hide drift.

What to do:
1. Look first, without changing anything. As the service user:
   `sudo -u goldbot -H git --no-optional-locks -C /opt/goldbot status --short --untracked-files=no` and
   `sudo -u goldbot -H git -C /opt/goldbot diff HEAD --stat`.
2. Find out how the change got there: a one-off script (see the rules above), a hand edit, or a checkout outside
   goldbot-deploy. Keep the diff for the postmortem: `git diff HEAD > ~/drift-<date>.patch`, in the admin's home and
   never in the repo.
3. Restore the state the record says runs.
   * **Tracked changes, HEAD right:** discard them as the service user, never as root:
     `sudo -u goldbot -H git -C /opt/goldbot restore --source=HEAD --staged --worktree -- <paths>`.
     Then compare each service's start time (`systemctl show -p ActiveEnterTimestamp 'goldbot-*'`) with the files'
     modification times. A service started after the edit may have loaded it, so restart that service.
   * **HEAD moved:** go back to the recorded sha with goldbot-deploy. It checks out the sha, restarts and checks the
     services, and records the result. goldbot-deploy takes HEAD as "running", so pick the form by direction:
     - HEAD is newer than the recorded sha: `sudo goldbot-deploy --rollback <recorded sha>`.
     - HEAD is older: `sudo goldbot-deploy <recorded sha>`, a fast-forward.
     - HEAD has diverged from main: neither form will run. This is an incident; stop and escalate.

     Do not run `git checkout` or `git reset` by hand: that leaves the running services on code nothing checked.
   * **Stray data file in the root:** find the script that wrote it (a relative output path, or "<stdout>" taken as a
     file name) and fix it. Then, as the service user, move the file out of /opt/goldbot to a directory outside the
     checkout. Delete it only once nothing needs it. No restart is needed.
4. Write the incident (docs/incidents/).

The line goes back to ok once HEAD is the recorded sha, the tree is clean and the root holds no stray data file. Brain value on 2026-12-01: clean, HEAD
b0d80037 = last deployed.

**MT5 boxes (`checkout_drift:mt5:<name>`, one line per box).** The brain judges each box from the box's own report,
`/usr/local/bin/goldbot-drift-report`. The report runs as mt5, read-only, and prints one fixed-format JSON line.
Changed paths stay on the box. The brain reaches it through a second ssh key that can only run that command
(`restrict,command=...`). The tunnel key is unchanged: it can forward the bridge port and nothing else. Nothing here
is a bridge file, so this deploys in market hours without a bridge restart. The line is absent until it is
installed. It refreshes once per box every 10 min. A HEAD that changed under 15 min ago is "deploy in progress".

Install (Claude runs it; nothing in the repo names a host):
1. On the brain, make the key as goldbot:
   `sudo -u goldbot -H ssh-keygen -t ed25519 -N '' -C goldbot-drift@brain -f /var/lib/goldbot/.ssh/id_drift`
2. On each MT5 box, as root:
   - `sudo bash mt5_bootstrap.sh <40-hex sha> --drift-only` installs the report and `goldbot-mt5-authorize-drift`.
     It uses root's own clone at exactly that commit, as every bootstrap step does. Without a sha it refuses.
   - `sudo goldbot-mt5-authorize-drift '<contents of id_drift.pub>'` authorises the key. It accepts only an exact
     ed25519 key line and replaces only the line holding that same key. It refuses the tunnel's key, and
     `goldbot-mt5-authorize` refuses the drift key, so the wrong .pub can never replace the bridge tunnel's line.
3. On the brain, write `/var/lib/goldbot/.ssh/drift.conf` with one block per box. It must be owned by goldbot with
   mode 0600: `sudo chown goldbot:goldbot` and `sudo chmod 0600` on it. ssh refuses a config others can write, and
   the file names the boxes. Each block holds:
   `Host goldbot-drift-<name>`, then `HostName` (the box's private address, from `/etc/goldbot/bridge-<account>.env`),
   `User mt5`, `IdentityFile /var/lib/goldbot/.ssh/id_drift`, `IdentitiesOnly yes`,
   `UserKnownHostsFile /var/lib/goldbot/.ssh/known_hosts` (the tunnel already pinned these hosts). Name each block
   after the box's first account. A box that hosts two terminals has one checkout, so it gets one block.
4. Check from the brain: `sudo -u goldbot -H ssh -F /var/lib/goldbot/.ssh/drift.conf -o BatchMode=yes goldbot-drift-<name>`
   must print one `{"v":1,...}` line. Then `goldbot run health` shows `checkout_drift:mt5:<name>` ok.

The health check itself always passes `BatchMode=yes`, `StrictHostKeyChecking=yes`, `ClearAllForwardings=yes`,
`ForwardAgent=no`, `PermitLocalCommand=no`, `ControlPath=none` and `UpdateHostKeys=no`, whatever drift.conf says. It
reads ssh's output as bytes, at most 513, and discards stderr. A box that sends anything else gives one WARN for that
box only.

On a box WARN, follow the same steps as above, on the box as mt5 (`sudo -u mt5 -H git -C /opt/goldbot ...`). A box
redeploys with its own goldbot-deploy. "can't check: ssh ... exit 255" means the box is down, the key was not
authorised, or the host key changed. Read `bridge:<account>` first: it tells you whether the box itself is up.

### aux.db growth (health `aux_growth`)

`aux_growth` WARNs when aux.db (with its WAL) is above 1 GB or more than 2,000 `exploration_feature_vectors` rows were
recorded in the last 24 h. Measured on the brain on 2026-12-01: 78 MB, 354-600 vectors a day of about 8 KB each.
Worst case with the engine's scorer is about 1,000 a day. The table is append-only and has no trim. Do not delete
rows or VACUUM it by hand: the vectors back the parity audit and the harm watch's third ĝ source. On a WARN: (1) read
the line's rows per day; a jump points at the writer (a scorer writing per arm instead of per distinct (timeframe,
decision), or a nightly job re-running). Check `job:` lines and the engine log. (2) check `disk` and the last backup's
size and duration (`backup_age`); the restore must stay within 1 hour. (3) open a backlog item for a trim or archive
policy. It needs data-engineer and quant sign-off before anything is removed. Then raise the budget in
goldbot/ops/checks/aux_growth.py with the new measurement. The `disk` check FAILs, and pages, near a full volume
whatever this line says.

### Arm demoted at load (health `arm_load:<account>`, told on Telegram)

REGISTRY-MISSING-HEALTH (trading-safety review 2026-12-15). The engine's loader keeps a row that must not send
configured with its entries refused (exits run) instead of failing: a sending row with no evidence reference, an
unlinked twin (`demote_at_load`), a config fault (below), or a learning row whose K row does not resolve in the research registry or whose
prereg doc is gone. Only the start journal said so. `arm_load:<account>` WARNs when a row that would run is refused
for one of those reasons, or when `state/research_registry.jsonl` cannot be read (every learning row then fails
closed). A learning run that ended (`until` past) is not a fault and is not listed.

* **"waiting for their learning K booking"** (ok line): the row's own K row is not in the registry yet, so it and its
  twin send nothing, by decision. The evaluator books the K rows on the registry host; the engine reads them at its
  next start. From the day after the row's `since` the same refusal WARNs.
* **"starting on their first day"** (ok line): the rows are booked and wait only for their `since` day; the engine starts
  them at 00:00 UTC on it without a restart (`exploration_arm_learning_started`).
* **"the running engine refuses N row(s) that a start now would run"** (WARN): the engine read the registry and the rows
  at its start and they were fixed since (the usual case: the K rows booked after the start). Restart that account's
  engine once in a closed market. The line names each arm with the engine's own reason (`arms_refused` in its state).
* **"the account's lot ... is not the broker's minimum lot"** (WARN; the engine also logs ERROR and journals
  `exploration_lot_refused` at start): the RiskGate refuses every level-touch entry of that account, exits run. Set
  `lot` in config/accounts.yaml to the broker's minimum (0.01 on gold) in a reviewed PR, then restart that engine in a
  closed market. `exploration_lot_unchecked` in the start journal means the broker's terms were not readable then.
* **`exploration_refused:registry_unread`** (journal row, no health line): the registry file changed while the engine runs.
  Entries wait for a background read of it, about a second; exits run. Nothing to do. If no exploration entry follows for
  minutes, the file cannot be read: restore it as below. A row that then refuses an arm is journalled
  `exploration_refused:arm_unqualified` with the rule.

* **"arm config fault: ..."** or "a learning arm takes no growth sizing / pyramid adds" (CONFIG-FAULT-STOPS-ENGINE): the
  row or its registration in config/accounts.yaml breaks a configuration rule: a shared id whose row could send, a GEO
  row on an account without `geo_policy`, a policy row's sizing, base row or cohort, controls whose shares of a pot
  exceed 1. The deploy preflight refuses such a config, so on a host it came from a hand edit or a restored file:
  `git -C <checkout> diff config/`. Put the reviewed file back, then restart that engine once in a closed market. The
  row's open positions keep their stop, target and hold meanwhile. The hold is read from the row as it is now: if the
  rule body was edited too (`hold_bars`, the timeframe), an open position closes at the edited hold, not the one it was
  opened under. Rulings on what still refuses the start, and why: docs/ops/ruling-2026-12-30-config-faults-at-load.md.
* **An open GEO ticket on an account without `geo_policy`** (ruling 4 there): no store is wired to read its template, so
  every open GEO ticket, trailing or not, raises an exit fault at each close. While one is open that engine refuses
  every entry (`tick_error`) and health FAILs after five minutes. Its broker stop, target, hold and the weekend rule
  still work. It ends when the ticket closes, or when `geo_policy` is restored and the engine restarted.

* **"bad row: ..."**: the registered arm's row in the spec does not validate. The engine keeps it from its last good row
  with entries refused, or refuses to start when it has none. The deploy preflight refuses it too. Same steps.

What to do: read the reason (it names the row and the rule). A registry renumber or a missing registry: restore the
registry from the last backup (0.6) or re-run registry_sync, then restart that account's engine once in a closed
market; an evidence reference: the research owner fixes the row (`evidence`, `k_id`) in a reviewed PR. Recovered when
the line is back to ok after the engine's next start. (The sr-v4 gate lines that stood here were removed under the
focus directive 2026-12-15: sr-v4 closed.)

### Level windows refused (health `level_window:<account>`, told on Telegram)

WARN: "level arm(s) with every close refused for 24 h". The engine cannot trust the boxes in that arm's window, so it
decides and records nothing for it. The check is separate from `arm_load:<account>`, so it is sent even while that one
already warns. Read the reason in brackets:

* `history_gap`: minutes are missing inside the window (375 bars: about 4 trading days on 15m, 16 on 1h, 65 on 4h); the
  background fill heals it when the broker has the minutes, see `history_gap:<account>`.
* `no_pivot_in_window` / `last_pivot_too_early`: the engine holds too few bars, as after a start on a short store (4h
  needs about 312 bars, 54 trading days); it clears as the history fills.

Exits are not affected. It is back to ok at the first close the engine accepts.

### rl-v1 daily chain (health `rl_chain`, told on Telegram)

Unscheduled since 2026-12-11: rl-v1 closed by dependency 2026-12-05 (docs/research/prereg-2026-11-30-rl-v1.md), so
rl_shadow, rl_targets and rl_update are out of JOBS (code kept) and `rl_chain` is absent. If one is scheduled again,
health `learning_jobs` FAILs. The rest of this section applies only if a new card reopens the chain.

The chain is rl_shadow 21:05 -> rl_targets 21:10 -> rl_update 21:15 UTC. Each step waits for the previous step's
mark in aux `rl_job_marks`. A job can finish ok and still leave its step undone. `rl_chain` judges the latest 21:00
cutoff at least an hour old: from 22:00 UTC, that day's.

It WARNs on:
* the first missing link per broker: rl_shadow's or rl_targets' mark, or an rl_update that skipped the broker as
  `targets_pending` or never reported the cutoff;
* a served posterior older than 49 h. The engine then refuses `rl_gate:stale`, and the RL arms take no entries.

What to do:
1. Read `job:rl_shadow`, `job:rl_targets` and `job:rl_update`, and the scheduler journal
   (`journalctl -u goldbot-scheduler --since "today 21:00"`). The usual cause is a step that started late, after a
   long job or a scheduler restart, so the next step found no mark.
2. Nothing needs re-running. The next night catches up: rl_shadow fills every event with no row, and rl_targets
   writes every settled day. One miss costs one day of fit.
3. If the same link is missed two nights in a row, the posterior goes stale at 49 h. Fix the cause before the third
   21:05. The rl jobs are not on the run-job allowlist, so a same-day re-run is a code change that needs quant
   sign-off.

The line is absent while RL is off (no enabled demo probe_only account on an rl-v1 broker) and before the chain ever
ran. While dp-v1 is not served, rl_update reports `dp_v1_unserved`. That is RL off by design: the line stays ok and
the posterior age is not judged.

Never FAIL (deploy-watch note): `dp_serving` and `rl_chain` read ok, or are absent, while DP and RL are off on
purpose. A deploy that turns either one to WARN is reported as `deployed_degraded` with its name. Read the line
before acting: it is not a reason to roll back. Tests: tests/test_rl_chain_health.py.

### A scheduled job that runs but produces nothing (`job:<name>` WARN "produced nothing since ...")
The job finishes without an error and gave no output for its stated days (`goldbot/ops/job_output.py` RULES: 3 for a
daily job, 5 for a weekday one, 14 for a weekly one). Output is what is new: the last day's ticks or headlines, a newer last bar, never stored history. The line quotes what the job answered: fix that cause, then re-run the job (below)
or wait for its next slot; the first run with output clears it. A line that says `idle: <why>` is a job with
legitimately nothing to do (switched off, no broker box, market closed, empty queue) and needs nothing. Nothing here
trades or blocks an entry or an exit.

### Re-running a scheduled job (`run-job`, `job:<name>` failed)

Use it when `job:<name>` reads failed (or a slot was skipped) and the next slot is too far away, for example the
Sunday `self_retrain` that failed on a bug fixed the next day. It runs the job now, for its most recent slot, exactly
as the scheduler would: same code, same settings, same run record (`job:<name>` shows the result), same per-job lock.
Every guard inside the job still applies. Claude runs it; the brain, as root's shell:

```
sudo systemctl start --no-block goldbot-run-job@self_retrain   # returns at once; a retrain runs for hours
systemctl status goldbot-run-job@self_retrain                  # activating = running; failed = exit 1 or 2
journalctl -fu goldbot-run-job@self_retrain                    # follow it: the record it printed, or why refused
```

A failed or refused run stays loaded as `failed` (status, `systemctl --failed`) until it is cleared; clear it once
you have read the journal: `sudo systemctl reset-failed 'goldbot-run-job@*'`. Deploys never touch these units (they
are not restarted, so a failed one is never run again by a deploy).

Another slot (it must be one of the job's slots, not older than its last recorded one, not in the future):

```
sudo systemd-run --uid=goldbot --wait --collect --pipe -p WorkingDirectory=/opt/goldbot -p Nice=10 \
  -p Environment="PYTHON_KEYRING_BACKEND=keyring.backends.fail.Keyring GOLDBOT_ALLOW_PLAINTEXT=1" \
  -p NoNewPrivileges=true -p PrivateTmp=true -p ProtectSystem=strict \
  -p ReadWritePaths="/opt/goldbot/state /opt/goldbot/logs /opt/goldbot/data /opt/goldbot/models /var/lib/goldbot -/opt/goldbot/raw" \
  /opt/goldbot/.venv/bin/python -m goldbot.ops.run run-job self_retrain --slot 2026-11-29T15:00:00Z
```

Never run it as root (refused) or as another user than the one owning `state/aux.db` (refused). Exit 0: the job
finished ok; 1: it failed (recorded, as in the scheduler); 2: refused, with the reason:

* **unknown job / not on the run-job allowlist.** Allowed: feed_reconcile, broker_ledger, tick_record,
  tick_record_winter, broker_m1_copy, limits_job, model_watch, arm_lifecycle, har_days, har_days_retry, self_retrain,
  nightly_costs, daily_review, weekly_review, findings_check, loop_check, registry_outbox, backup, discovery_nightly,
  monthly_walkforward, cost_refresh_check. Refused with their reason: tournament, saturday_retrain, research_director
  (the scheduler holds `state/population.json` in memory and saves it whole, so a change would be undone or revive a retired agent),
  recalibrate and drift_watch (the live book reads their output); they run only at their slot.
* **already succeeded for slot ...** add `--force-rerun` to run it again. Refused for self_retrain,
  discovery_nightly and monthly_walkforward: a second look is an extra trial with no K row; only a failed or missed
  slot of theirs runs.
* **is running now (lock held)**: the scheduler or another run-job is running this job. Wait for it; it never waits.
* **<lock> is running (its lock is held)**: the scheduler or another run-job runs a job (two heavy jobs on the
  2-vCPU brain). Wait for it; `--concurrent` does not override this. A record that shows a job started and never
  finished (a scheduler that died mid-job) does not block run-job: only a held lock does.
* **in the discovery window 00:55-04:10 UTC**: wait, or add `--concurrent` (systemd-run form) when it cannot wait.
* **no aux.db / no scheduler heartbeat / no scheduler_jobs row**: wrong directory or a host where the scheduler never
  ran; nothing was created.
* **older than its last recorded slot / not a slot / in the future**: pick the slot `job:<name>` names.

A deploy waits while a run-job runs (`goldbot-run-job@*` active or a `state/.job-*.lock` held), as for a scheduler
job; `--interrupt-jobs` stops every `goldbot-run-job@*` first and says so (start it again after the deploy). While a
run-job runs a job the scheduler does not run that job; it also holds back the jobs that read what that job rewrites
(`CONFLICTS` in goldbot/ops/scheduler.py: while self_retrain runs, model_watch and drift_watch wait, logged once as
"waits for self_retrain") and runs them after it, within their `max_late`. Every other job runs on time. A run record
that says a job is running while its `state/.job-<lock>.lock` is free (a scheduler that died mid-job) does not block
a deploy: it prints "stale run record: <job>" and goes on. A run that was killed (OOM, `systemctl stop`) releases its lock with the process; its record shows it started
and never finished (`job:<name>` "never finished"). Start it again: the slot did not succeed, so no flag is needed.
Health `scheduler:lock` WARN: the scheduler could not take a job's lock (check `state/` ownership: `goldbot:goldbot`)
and ran it unlocked; fix the ownership, restart the scheduler.

### Rebuilding a monthly review

Use it when a stored monthly review is wrong because of a bug fixed since: the `monthly_review` job builds a month once
and leaves it alone. Add `--dry-run` first: it prints the rebuilt review and stores and sends nothing. On the brain:

```
sudo systemd-run --uid=goldbot --wait --collect --pipe -p WorkingDirectory=/opt/goldbot -p Nice=10 \
  -p Environment="PYTHON_KEYRING_BACKEND=keyring.backends.fail.Keyring GOLDBOT_ALLOW_PLAINTEXT=1" \
  -p NoNewPrivileges=true -p PrivateTmp=true -p ProtectSystem=strict \
  -p ReadWritePaths="/opt/goldbot/state /opt/goldbot/logs /opt/goldbot/data /opt/goldbot/models /var/lib/goldbot" \
  /opt/goldbot/.venv/bin/python -m goldbot.ops.run rebuild-monthly-review --month YYYY-MM
```

It needs no broker or bridge, only the snapshots and records in `state/`; missing ones never read as reconciled. The
replaced version stays in the row (`earlier`). The month's open `review-monthly` issue gets one comment and is closed when
no flag is left; no Telegram message goes out. The output holds amounts: never paste it into an issue or a commit.
Exit 0: done, or nothing new; 1: the build failed (the stored review stands) or the issue was not updated (run it
again); 2: refused, with the reason (month not over or never reviewed, job running, root, issue lookup failed).

### sr-v4 harm watch: one-off re-record

- Run it only as the service user through systemd, never as root and never from a TTY: `sudo systemd-run --uid=goldbot --wait --collect --unit=goldbot-sr-v4-harm-rerecord -p WorkingDirectory=/opt/goldbot -p Environment="PYTHON_KEYRING_BACKEND=keyring.backends.fail.Keyring" /opt/goldbot/.venv/bin/python -m goldbot.research.sr_v4_harm rerecord --account <A> --arm <ARM> --model <M> --day <D> --reason "<text>"`.
- Readers (the watch, `load_state`, health `sr_v4_harm`) read the view `sr_v4_harm_days_current`. It hides a superseded day row and shows its re-record once. Nothing is updated or deleted.
- Exit 0 means re-recorded (the unit journal holds the old and new rows). Exit 2 means refused and nothing was written: no reason given, root, not the owner of `state/aux.db`, the job lock held or not takeable, not the latest day, already re-recorded, a broken chain, fired or out of envelope, not ready, or v0 not loadable.
- A rollback below the re-record's commit must not span a 00:20 UTC `sr_v4_harm` run: an older release reads the table, not the view, and enters the next day from the superseded state. Health `sr_v4_harm` WARNs on that forked chain, and FAILs on an audit row without its re-recorded row.
- A restore from a snapshot taken before the re-record loses the supersede row. Recover the old and new rows from the unit journal (`journalctl -u goldbot-sr-v4-harm-rerecord`) and tell the quant reviewer; do not re-record from memory.

### Learning liveness, model influence and stop coverage (`learning:<name>`, `watch:<name>`, `model_influence`, `stop_coverage`)

These checks judge learning by what it wrote, not by whether a job ran (plan 2026-11-25 S5). Each learner and
watcher has its own check. Claude runs every step below; the owner does nothing.

- **`learning:<name>` WARN `0 rows` or `no output for ...`**: a learner that is switched on wrote nothing within its
  cadence (72 h for the fill-driven cost_cells and arm_lifecycle_verdicts). Read the job (`job:<name>` in
  `python -m goldbot.ops.run health`) and its log. Then revive the learner, or move it from `LEARNERS` to `RETIRED`
  (goldbot/ops/checks/learning.py) with its date and reason, recorded in HANDOFF. The WARN becomes a FAIL (Telegram)
  48 h after the grace start, which is the first deploy at or after 2026-11-26 22:00 UTC. Never switch a learner off
  just to quiet it: an off learner still WARNs, with its flag.
- **`learning:<name>` ok `retired <date>: ...`**: deleted from judgement on purpose. To revive it, move it back to
  `LEARNERS`.
- **`watch:drift_watch` WARN `watches k of n self-retrain model(s); missing ...`**: drift.json `self_retrain` lacks
  those model ids. Check `job:drift_watch` and drift.json `errors.self_retrain`. Until it is fixed, drift is blind for
  those models; demote them if the fix takes longer than the FAIL window.
- **`model_influence` WARN `0 of N candidates ... scored`**: no model touches a decision. It never FAILs. The fix is a
  model that passes its gate and an engine path that reads it, never a looser gate. The count is refreshed every
  15 min.
- **`self_retrain` WARN `run of <date>: ...`**: a late run, under 50 % of labels used, a broker with 0 labels, or 0
  active models. These are expected until the label unlock (#451) and sr-v3 land. They are inputs for that work,
  not engine faults.
- **`stop_coverage:<account>` FAIL**: an open position has no broker-side stop. An `own` one: the engine re-sends a
  stop it knows at reconcile; if the FAIL persists, set the stop in MT5 now. A `foreign` one (another magic or a
  manual trade): the engine never touches it, so set the stop in MT5 on that account now. Treat either as an
  incident: the broker stop is the one guarantee that survives the brain.
- **`stop_coverage:<account>` WARN `stop coverage unknown`**: the positions are unreadable, partly listed, or the
  engine state is stale. Look in MT5 directly until the engine reads again.
- **Weekly numbers**: `sudo -n -u goldbot /opt/goldbot/.venv/bin/python scripts/learning_kpis.py --state-dir
  /opt/goldbot/state [--to "2026-11-27 21:00"] [--json]` prints K1 usable rows (broker x class x 9 tf), K2 influence
  with its money effect, K4 liveness and self-retrain drift. It is read-only, and it goes at the top of the Friday
  #34 report.

### needrestart

Health WARN `needrestart` (outage 2026-11-14: unattended-upgrades restarted 12 goldbot units at 06:58 on a
Saturday): needrestart is installed on this host but `/etc/needrestart/conf.d/goldbot.conf` is missing, so the next
library update may restart goldbot units mid-session. On the brain, as root, from root's own clone (`$OPS` =
`goldbot/ops/linux` in it), run the bootstrap's two lines again:
`install -d -m 755 -o root -g root /etc/needrestart/conf.d` and
`install -m 644 -o root -g root "$OPS/needrestart/goldbot.conf" /etc/needrestart/conf.d/goldbot.conf`.
The WARN clears on the next health pass. Nothing is restarted by this; library updates land at the next attended
restart or reboot.

### CPU steal (`cpu_steal`)

Health WARN `cpu_steal`: the cloud hypervisor gave this host's CPU to other guests for more than 20% of the time in
every minute of the last 10 (outage 2026-11-12..14: 35-58% on the MT5 boxes slowed the engines without crashing
anything). Nothing is halted. If it lasts for hours, note it on issue #34; a move to another shape or region is an
owner decision (spending). The check reads the brain only; the MT5 boxes are BACKLOG 256.

### Idle host (`host_idle`)

The provider may reclaim a free host it deems idle. Its rule (read 2026-12-28, "Reclamation of Idle Compute Instances" on
<https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm>): over 7 days the 95th
percentile of CPU use, the network use **and** the memory use (A1 shapes, which the brain is) are **all** under 20%. One
of them at 20% or more is enough to be safe. The page does not say how it measures network or memory, whether a reclaimed
host is stopped or deleted, or how much notice it gives.

`host_idle` takes the 95th percentile of each from the brain's own `sysstat` (10-minute averages, 7 days kept). Memory
leaves out the page cache; the provider's own reading is probably 2 to 3 points higher.

| `host_idle` says | Do |
| --- | --- |
| warn `all under the provider's 20% idle limit` | Expected since the engines stopped on 2026-12-21. It clears when real work comes back. **Never run something only to look busy**, and do not change the plan (no spend until a strategy is proven). Keep the way back ready, below. |
| warn `can't check` | `systemctl status sysstat-collect.timer` and `ls -l /var/log/sysstat` on the brain. On a rebuilt host: `sudo apt-get install -y sysstat && sudo systemctl enable --now sysstat sysstat-collect.timer sysstat-summary.timer`, then 7 days to fill. |
| ok | Nothing. |

**The trend.** The first health pass of each week (from Monday 00:00 UTC) that has a full 7 days stores the three values in
`state/health_outages.db` (table `host_use_weekly`, in the nightly backup). Read them, oldest first:
`sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.host_use'`. `weekly value not stored` in the
health line: the disk is full or the file is damaged; the week is stored by the next pass that can.

No Telegram alert is sent, since nothing on the brain clears it; the daily digest lists it. **While it warns**, check once a week that:
1. `goldbot run health | grep -E 'backup_age|restore_drill|object_storage|deadman'` is all `OK`. The backup is what a
   rebuild starts from, and the outside alert is what tells you the host is gone.
2. the restic password is in the password manager and the Mac's `raw/` holds the bar history: neither is in the backup.

**If the host is gone** (the outside alert fires, ssh does not answer, the console shows it stopped or terminated): if it
is only stopped, try to start it once. If that is refused, rebuild: 0.6, "Restore after losing the brain", on a new
free A1 host (0.2; capacity is often short, so try each availability domain). The 1 hour target is not proven ("Rebuild
drill"). With no engine running and no position open, no trade waits for it; if either is not true, first check the
positions in MT5, because time and weekend exits do not run while the brain is down.

### Planned deploy missed (`deploy_slot:<host>`)

A version approved on Telegram is recorded by the approval itself (`deploy_slot:approved:brain`, due at once). Any other
deploy planned for later is only noticed when it is recorded. Record it on the brain as soon as it is planned (the record
starts nothing, it only watches):

```bash
sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.deploy_slot plan <40-hex sha> --at 2026-12-10T21:00Z --host brain'
```

Repeat `--host` for more hosts: `brain`, or an MT5 box by its name in the drift list (`goldbot-drift-<name>`; a wrong name
prints the list). `show` lists the open plans, `cancel <host>` ends the host's plans. A host has one open plan of each kind: a new one replaces it.
**To test the alert, add `--drill`** (any 40-hex id the host does not run). It is told on Telegram and on issue #34 as a drill,
never as a fault, touches no real plan, and ends by itself an hour after it was due.
**A planned rollback is not covered**: the check asks whether the host has the version, and a newer one always does, so `plan`
refuses a version the host already has. Check a rollback by hand.

30 minutes after the time, health compares the version with what the host runs. Time inside a restart hold does not count:
the brain's opens and Friday evening while an account has its box, and Mon-Fri 07:00-21:00 UTC for a box. A miss is told
on Telegram once it held for the usual alert window (about 5 minutes) and in a comment on issue #34, whether or not
Telegram delivered it (at most 3 tries, and none after a lost answer, so a repeat is rare: a 502 or 504 answer, or service restarts while Telegram is down). A box recorded as reclaimed (0.3f) is never judged and its plan ends.

| `deploy_slot` says | Do |
| --- | --- |
| ok `planned for ...; judged at ...` | Nothing: the time is ahead. |
| warn `did not run on <host> ... no attempt recorded` | Whatever was to start it never did (a sleeping machine, a lost timer). Check that the version is still wanted, then deploy it now (0.5) or plan it again. |
| warn `... last attempt: refused` or `rolled_back` | Read the reason in the deploy message on Telegram, or in `state/deploys.jsonl`. Fix it and deploy, or cancel the plan. |
| `DRILL, a test of this alert` | Nothing: somebody runs a drill. |
| ok `not applied yet, followed by deploy_approval` | Read that line: kept on purpose (warn), or the deploy timer does not run (fail, 0.5). |
| warn `... no finished deploy of it is recorded` | The files moved but goldbot-deploy never finished: `journalctl -u goldbot-deploy -n 100`, then "Checkout drift". |
| warn `can't check ... git here does not know a commit` | Usual when nothing ever fetched the version: it runs what the line says. Treat it as not run. |
| `a deploy ... is in progress or just ended` | Wait: the line keeps its earlier status until the deploy is settled. |
| warn `can't check ... its commit cannot be read` | A box: see "Checkout drift". The brain: `git -C /opt/goldbot rev-parse HEAD` as the goldbot user. |

The warning ends when a finished deploy put the version or a newer one on the host, or when the plan is replaced or cancelled. A rollback by
hand ends an approved version's plan. While an approval's file waits, `deploy_approval` follows it instead: a
warning while the script keeps it on purpose, a failure, posted on issue #34 too, when nothing applies it or after 4 hours.

### Order not confirmed

Health WARN "order(s) not confirmed by the broker" (BACKLOG 72): on the MT5 box, open the terminal and look in Trade for a
XAUUSD position with the engine's comment and in History for its deals; if it is open without a stop, set the stop the
notice names. The engine keeps looking and refuses new entries until it settles; the WARN clears by itself.

### Closed-trade record lost (`closed_records_lost`)

Health FAILs when a closed trade's record could not be written after its retries. An exploration close that is lost
counts against its arm's budget on its own day. After that day the arm counts as already traded (no first trade)
until the record is written, and the journal says `exploration_blocked_lost_record` once a day. Claude runs the repair
on the brain:

```bash
sudo systemctl stop goldbot-engine@icm-probe      # the engine only: keep the supervisor (bridge) running
python -m goldbot.ops.run repair-lost-record icm-probe --dry-run   # what it would write
python -m goldbot.ops.run repair-lost-record icm-probe             # writes the records, clears the lost list
sudo systemctl start goldbot-engine@icm-probe
```

It holds the account's engine lock while it runs: the engine will not start until the repair ends, and a
running engine makes the repair refuse. It writes each record from the broker's deals, marked `censored`. It names the ones it leaves: `not_exploration` (a
strategy's or cost probe's record, written by hand from the MT5 History), `no_exit_deal` and `deals_unreadable`
(try again later). It never places or closes an order. Exit codes: 0 = all repaired, 1 = some left, 2 = refused
(the engine is running, the account is unknown, or there is no bridge endpoint).

### Outside alert (dead man's switch)

Telegram alerts come from the brain itself, so a dead brain cannot report itself. A free check on Healthchecks.io
covers that: the Telegram service pings it from its own liveness thread every min(60 s, half of
`telegram.deadman_every_min`) (2 min: every minute), whatever the health pass is doing, and pings `<url>/fail`
(body: the failing check names, nothing else) only for a FAIL that held for the alert window (3 passes and 5 min,
the same rule as the Telegram alerts; the immediate list at once), when a Telegram alert failed on two passes in a
row, or when no health pass completed for 5 min (a frozen service). A FAIL still inside the window keeps the check up
(the ok ping's body names it). It pings only once a health pass completed (or the last one, under 5 min old, was read
back at start), so a service that crashes in every pass goes silent and the check turns down. A deploy restart is not
an email: the liveness thread beats until the old process exits and at once in the new one. Healthchecks.io emails
you, or messages you on Telegram through its own bot,
when the pings stop or a fail ping arrives. It does not depend on this server. Code: `goldbot/ops/deadman.py`,
ADR 0014.

**Set up (once, 5 min; docs/deploy/first-deploy.md P7 and step 8b):**
1. healthchecks.io -> sign up (free Hobbyist plan) -> **Add Check**: name `goldbot brain`, Schedule **Simple**, Period
   **2 minutes**, Grace **3 minutes** (so a dead brain is reported within about 6 minutes). If you change
   `telegram.deadman_every_min`, change the Period to match.
2. Integrations: email is on by default; add **Telegram** (Healthchecks.io's own bot) if you want it on your phone too.
   Delete nothing else; the default integrations are enough.
3. Copy the check's **ping URL** (`https://hc-ping.com/<uuid>`). It is a secret: anyone with it can mark the check up.
   Keep it in your password manager only. brain: `goldbot accounts set deadman-url` and paste it at the hidden prompt.
   Never put it in config, a shell command line, the repository or an issue.
4. Within 2 minutes the check turns **up** on healthchecks.io, and `goldbot run health` shows `deadman` ok.

**Health `deadman` WARN:** "not set" -> step 3; "not an https:// URL" / "has no host" -> store the URL again, exactly
as copied. The WARN is not sent to Telegram (it shows in `/status` and the digest).

**Healthchecks.io says DOWN** (no ping within period + grace). Check in this order:
1. Can you reach the brain at all (`ssh brain`)? No: the host is down or unreachable. Oracle console -> the instance
   -> start or reboot it. Open positions keep their broker-side stop and target meanwhile; exits need the engine and
   the bridge, so restoring the brain is the priority.
2. `systemctl is-active goldbot-telegram`; not active -> `journalctl -u goldbot-telegram -n 50`, fix, then
   `sudo systemctl restart goldbot-telegram`. The pings come from this service, so a crashed Telegram service is
   reported here. That is intended: it is also your alert path.
3. Active, but no pings: `journalctl -u goldbot-telegram | grep "dead man"`. "ping failed: HTTP 404" -> the check was
   deleted or the URL is wrong (store it again). "URLError" or "TimeoutError" -> outbound HTTPS from the brain is
   blocked (Oracle security list or egress) or healthchecks.io is down. The log never prints the URL.
4. "health pass" exceptions in the same log: the checks themselves crash. After 5 min without a completed
   pass the switch pings `/fail` with `health_checks_not_completing`, by design.

**Healthchecks.io says DOWN after a fail ping:** health has a FAIL, or a Telegram alert failed to send. The ping's
body (Healthchecks.io -> the check -> Events) names the failing checks; run `goldbot run health` for the reasons. If
the body says `health_checks_not_completing`, see 4 above; if it says `telegram_alert_undelivered`, Telegram rejected
the alert: check the bot token and `allowed_user_ids`
("Telegram is silent" above). The check turns up again by itself at the first healthy pass.

**Rehearse** (after any change to the brain's alerting, and once a quarter): `sudo systemctl stop goldbot-telegram`;
expect the DOWN email within about 6 minutes; `sudo systemctl start goldbot-telegram`; expect UP within 2 minutes.

### Engine loop stuck, and the watchdogs (brain and MT5 box)

**What protects you.** Each engine's loop writes `state/heartbeat_engine-<account>.json` on every pass, at most
every 15 s, with or without ticks. It also pings the systemd watchdog. If the loop stops for 300 s, systemd ends the
engine with SIGABRT, which writes every thread's Python stack to the journal, and starts it again. The start
reconciles orders and positions with the broker, as after any restart. Stops stay with the broker the whole time,
and no exit waits on any of this. The start itself (bridge connect, warm start, model load) may take up to 15
minutes; a start that hangs longer is ended and started again.

**`engine_loop:<account>` FAIL** ("engine loop silent for ..."; fails after 150 s of silence,
alerted on Telegram once that held 5 min, market
open or not):
1. `sudo journalctl -u goldbot-engine@<account> -n 300`. "Watchdog timeout" followed by a Python stack means systemd
   killed a stuck loop. Keep that stack: it is the root cause, and it goes into a postmortem in `docs/incidents/`.
2. Wait 5 minutes. After a watchdog restart the check goes WARN ("engine starting") and then ok. It needs no action.
3. If it is still failing, `systemctl status goldbot-engine@<account>`:
   - restarting every few seconds: the start fails. The `engine:<account>` line or `startup_error` in
     `state/engine_<account>.json` names the cause, which is often the bridge (`bridge:<account>`, see below);
   - "activating" for many minutes: a slow start. At 15 minutes systemd ends it and the check FAILs "still starting";
   - active but silent: `sudo systemctl restart goldbot-engine@<account>`. Restarting is safe (reconciliation on start).
4. **"engine start silent" or "still starting after ..."**: the same steps. A start never blocks exits, because
   positions it has not yet reconciled keep their stops at the broker.

**Bridge restarted by its watchdog (MT5 box).** The bridge runs under Wine, which cannot ping systemd, so
`goldbot-bridge-watchdog@<account>.timer` probes `GET /health` on 127.0.0.1:8765 every 2 minutes instead. After 3
failed probes 20 s apart it restarts `goldbot-bridge@<account>`. It skips the first 5 minutes after a start and any
unit restarted while it probed. When the brain shows `bridge:<account>` FAIL, or the engine restarts because of a
lost bridge reply:
1. On the MT5 box, `sudo journalctl -u goldbot-bridge-watchdog@<account> -n 50` shows whether it restarted the bridge
   ("did not answer GET /health 3 times; restarting it"), and `sudo journalctl -u goldbot-bridge@<account> -n 200`
   shows the bridge's own log.
2. If it keeps restarting, open the terminal over VNC (0.3). Check that it is logged in, that algo trading is
   enabled, and that no dialog is open.
3. `systemctl list-timers 'goldbot-bridge-watchdog@*'` shows that the timer is running. To pause it for maintenance,
   run `sudo systemctl stop goldbot-bridge-watchdog@<account>.timer`, and `start` it again afterwards.

The same watchdog also reads the terminal's state from `/health`. The probe runs as `nobody` and passes on a single
word, never the reply itself. The watchdog acts on that word alone:
- `not_running` or `not_connected` on all 3 probes, with the terminal unit up for at least 10 min: it restarts
  `goldbot-mt5-terminal@<account>`, which restarts the bridge with it.
- The bridge restarting 3 times without settling while the terminal has been up for 10 min: the terminal is hung and
  the bridge cannot attach to it, so the watchdog restarts the terminal unit.
- `not_logged_in` or `wrong_account`: it logs the state and never restarts anything. On `not_logged_in` the bridge's
  background self-heal thread (every 30 s) logs the terminal in from the keyring, never inside `/health` or an RPC,
  with the backoff, hourly cap and refused-password mark of 0.3. Each login takes at most 15 s; meanwhile `/health`
  answers within 2 s as `not_logged_in` with `"login": "in_progress"`, and RPCs get a prompt 503 (the engine sends a
  close again). `/health` also shows `"login": "refused"`, `"rate_limited"` or `"waiting"` when a login is held
  back. Never on `wrong_account`.
It restarts the terminal at most once every 10 min.

### Two accounts on one MT5 login (`accounts`, `reconcile:<account>`)

Incident 2026-10-19..25: icm-probe's terminal ran on icm-demo's login and every check passed. Now:
- `config/accounts.yaml does not load: ... resolve to the same MT5 login and server` (health `accounts` FAIL; every
  engine refuses to start): two enabled accounts hold one login in the brain's keyring. Store the right one with
  `goldbot accounts set mt5-login-<account>` (hidden prompt; Claude runs it, the number never goes in a chat or file),
  copy it to that account's box as in 0.3b B6, then restart the engines. Disabling one account also clears it.
- `reconcile:<account>` FAIL "terminal on one MT5 login with <other> the same day": the daily ledger read both
  terminals on one login (only a one-way fingerprint is kept). Check each box's terminal login (0.3 "Later logins"),
  then `goldbot-mt5 login <account>` on the wrong box.
- `reconcile:<account>` WARN "balance and equity identical to <other>'s snapshot": the same check for days the
  fingerprint cannot cover (two idle accounts at one opening balance also match; then it clears on the first trade).
Fills of the days two accounts shared a login stay out of every read until the data-engineer clears them.

### Terminal down (`terminal:<account>`)

The terminal runs in its own unit, `goldbot-mt5-terminal@<account>`. That unit is the only thing that starts it. It
restarts the terminal 15 s after it dies (on Ubuntu 24.04 the wait grows to 10 min) and refuses to start a second
copy. The brain's `terminal:<account>` check reads the state from the bridge. In every state below, entries are
blocked, stops and targets stay with the broker, and nothing is lost by waiting:
- **"not running on the MT5 box; it is being restarted"**: normally clears within 1 to 2 minutes, because the unit
  starts the terminal again and the bridge re-attaches. If it still fails after 10 minutes, on the box run
  `systemctl status goldbot-mt5-terminal@<account> goldbot-bridge@<account>` and
  `sudo journalctl -u goldbot-mt5-terminal@<account> -n 100`. The line "a terminal64.exe already runs for mt5" means
  a terminal was started by hand. Stop that copy with `sudo pkill -u mt5 -f terminal64.exe`, then run
  `sudo systemctl start goldbot-mt5-terminal@<account>`.
- **"running but not logged in (saved login lost?)"**: the bridge logs the terminal in from the keyring by itself,
  to the configured login only, within about 30 s (its self-heal thread), and serves once it sees
  the right account. This includes a terminal at the "Select a company to open an account with" wizard: the bridge's
  attach fails there (`mt5.initialize failed: (-10005, 'IPC timeout')`) and it logs in from the keyring before
  attaching again. If it stays down, on the box run `goldbot-mt5 login <account>`: `ok` clears it; `failed: ...`
  names why (`no password stored`: `goldbot-mt5 accounts add <account>`; `password refused`: nothing is sent until
  you store it again with `goldbot-mt5 accounts set mt5-<account>`, see 0.3; `curl -s 127.0.0.1:8765/health` shows
  `"login": "refused"`; `refused: ...`: the login is not the registered account, see the last bullet; `-10005` at the wizard:
  `goldbot-mt5 login <account> --dismiss-wizard`, which presses Escape on the terminal window first, unverified).
  `sudo journalctl -u goldbot-bridge@<account> -n 100` shows the bridge's tries. Only if the command keeps failing:
  stop the watchdog timer (`sudo systemctl stop goldbot-bridge-watchdog@<account>.timer`), log in over VNC as in
  0.3, steps 1 to 5, ticking *Save password*, and start the timer again afterwards. If the bridge had already seen the right account before the login was
  lost, it keeps passing calls through: reads and closes keep flowing (exits are never gated), and the terminal
  answers what it can. Orders still fail the account check on every send.
- **"AutoTrading is off: the terminal refuses every order (10027)"** (`autotrading_off`): the terminal is on the
  registered account and connected, so reads and closes are served, but its AutoTrading (Algo Trading) button is off
  and it refuses every order and close with 10027 (the bridge refuses entries first, `terminal_autotrading_off`).
  goldbot cannot close anything meanwhile (time exits, Friday cut, kill switch): with open positions the check reads
  **CRITICAL** and only their broker stop and target protect them, so act at once. The watchdog logs it and never
  restarts for it. Restart the terminal unit; its start turns AutoTrading on (0.3b B4):
  `sudo systemctl restart goldbot-mt5-terminal@<account>` (the bridge restarts with it). If the token stays, the box
  predates the script: `sudo journalctl -u goldbot-mt5-terminal@<account> -n 20` shows no `AutoTrading:` line. Until
  its next attended upgrade (0.5) installs it, do it once by hand, with the watchdog timer stopped:
  `sudo systemctl stop goldbot-bridge-watchdog@<account>.timer goldbot-mt5-terminal@<account> && sudo -u mt5 -H bash /opt/goldbot/goldbot/ops/linux/mt5/mt5-experts-enable.sh && sudo systemctl start goldbot-mt5-terminal@<account> goldbot-bridge@<account> goldbot-bridge-watchdog@<account>.timer`
  (`/opt/goldbot` must be at a commit with the script: `sudo goldbot-deploy latest` first). The check then reads ok.
- **An entry refused `terminal_precheck_failed: order_check: none: (-2, 'Invalid "comment" argument')`**: the
  terminal's `order_check` rejected the order comment as over 29 characters (measured 2026-10-20, MetaTrader5 package
  5.0.6231 under Wine; 30 or more is refused, nothing is sent). goldbot sends at most 29 (`MT5_COMMENT_MAX`), so this
  means the box runs code from before that fix: `sudo goldbot-deploy latest`. Any other `order_check: none: ...` names
  the request field the terminal refused.
- **"not connected to the broker server"**: this is a warning for the first 5 minutes, then a FAIL. Check the box's
  network, then check the terminal's corner indicator over VNC. After 10 minutes the watchdog restarts the terminal.
- **"logged in to a different account than registered"**: while the terminal is on another account, the bridge
  refuses every call, reads and closes included. It never reads or closes positions on an account it was not set up
  for. Your positions on the registered account keep their stops and targets at the broker. Over VNC, log in to the
  registered demo account (0.3). Calls flow again on their own once it is back. Never change `config/accounts.yaml`
  to match the terminal.

### MT5 LiveUpdate loop (`mt5_terminal:<account>`)

Incident 2026-12-06 (docs/incidents/2026-12-06-mt5-liveupdate-loop.md). The broker pushes a new MT5 build. The
terminal starts its updater and exits 0, which is how MT5 updates itself. If the updater dies with it, the terminal
comes back on the old build and does the same again, forever. Entries are blocked and stops stay at the broker, but
goldbot manages no exit on that account until the loop ends.

**Symptoms.**
- On the brain: `bridge:<account>` is unreachable. `mt5_terminal:<account>` FAILs with "MT5 LiveUpdate loop" or "MT5
  terminal restart loop". It refreshes every 10 min and needs the drift key (RUNBOOK "Checkout drift").
- On the box: `systemctl show -p NRestarts goldbot-mt5-terminal@<account>` keeps rising.
- In the terminal's log, read as mt5 (the log is UTF-16LE):
  `sudo -u mt5 sh -c 'iconv -f UTF-16LE -t UTF-8 ~/.wine/drive_c/MT5/ICMarkets/logs/$(date +%Y%m%d).log' | tail -20`.
  A second install (vantage-247 and others) has its own directory under `MT5/`. Each line is code, level, time,
  source and message, separated by tabs. In the loop, a `Terminal` line `MetaTrader 5 x64 build NNNN started` is
  followed by a line whose source is `LiveUpdate` and whose message is
  `start "C:\users\mt5\AppData\Roaming\MetaQuotes\Terminal\<hash>\liveupdate\terminal64.exe" /update /path:"C:\MT5\ICMarkets" /portable`.
  The terminal then exits with code 0, and the pair repeats with the same build number. When the update lands, the
  log shows `3 files updated` and then the start line with the new build.

**What heals it by itself** (a box installed at or after this change; mt5_bootstrap, mt5-box-upgrade install or
mt5-second-terminal):
- The terminal unit's stop runs `/usr/local/libexec/goldbot/mt5-liveupdate.sh stop-post`. It runs as mt5, only after
  an exit 0, and only when the log ends in a LiveUpdate line for that install. It runs the logged updater again inside
  the stop and waits up to 75 s.
- Then `journalctl -u goldbot-mt5-terminal@<account>` shows either `mt5-liveupdate: terminal64.exe of ICMarkets
  replaced after N s` or `... NOT replaced ...`.
- The next start loads the new build, and the bridge re-attaches on its own.

**Rollout on a box with a second install (Vantage).** The shared terminal template calls the hook without an install
directory, which means ICMarkets. The drop-ins mt5-instance.sh wrote before this change have no ExecStopPost line of
their own, so the hook would also run in the second install's unit. On such a box the hook therefore refuses, with
the journal line `mt5-liveupdate: more than one MT5 install on this box and no install dir given`. After the attended
install, re-run mt5-instance.sh for both accounts. Run it as root from root's own clone at the installed sha, once
per extra install: `sudo bash mt5-instance.sh <account> <install dir> <bridge port> --beside <sibling account> ICMarkets`.
Each run rewrites the drop-ins of both accounts. Then run `sudo systemctl daemon-reload`. Each drop-in then passes its own directory (`stop-post Vantage247`, `stop-post
ICMarkets`). Check: `systemctl cat goldbot-mt5-terminal@<account> | grep ExecStopPost` shows the account's own
directory. The new lines apply at each terminal's next restart.

**Manual recovery** (the hook said NOT replaced, or the box predates it). On the box, in this order:
1. Stop the watchdog timer and the terminal; the bridge stops with the terminal:
   `sudo systemctl stop goldbot-bridge-watchdog@<account>.timer goldbot-mt5-terminal@<account>`
2. Check that no terminal is left: `pgrep -u mt5 -af terminal64` must print nothing. If it does:
   `sudo pkill -u mt5 -f '[t]erminal64[.]exe'`
3. Run the update.
   - With the hook installed: `sudo -u mt5 -H env DISPLAY=:99 WINEDEBUG=-all /usr/local/libexec/goldbot/mt5-liveupdate.sh apply ICMarkets`
     (the install directory: `ICMarkets` or the second install's own). It prints `replaced` or `NOT replaced`.
   - Without it: copy the updater path from the LiveUpdate line in the log. Run it as mt5 in its own transient unit,
     so it is outside the terminal's cgroup:
     `sudo systemd-run --unit=mt5-liveupdate --uid=mt5 --setenv=HOME=/home/mt5 --setenv=DISPLAY=:99 --setenv=WINEDEBUG=-all /usr/bin/wine '<updater path>' /update '/path:C:\MT5\ICMarkets' /portable`
     On 2026-12-06 the exe was replaced in about 3 s. Then run `sudo systemctl stop mt5-liveupdate` and
     `sudo pkill -u mt5 -f '[t]erminal64[.]exe'`, in case the updater launched a terminal of its own.
4. Check the exe changed **as mt5**: `sudo -u mt5 stat -c '%s %y' /home/mt5/.wine/drive_c/MT5/ICMarkets/terminal64.exe`.
   Pitfall (2026-12-06): a plain `stat` runs as your login user. That user cannot enter mt5's 0700 home, so the stat
   fails and the exe looks "unchanged". Read anything under /home/mt5 with `sudo -u mt5`.
5. Start everything again: `sudo systemctl start goldbot-mt5-terminal@<account> goldbot-bridge@<account> goldbot-bridge-watchdog@<account>.timer`.
   Name the bridge explicitly. `Requires=` stopped it with the terminal, but starting the terminal does not start it.
   A box with this change's watchdog starts such a bridge within about 2 min and logs
   `goldbot-bridge-watchdog: ... starting goldbot-bridge@<account>.service`. An older box does not.
6. Verify: the log says `... files updated` and `build NNNN started` with the new number; `curl -s 127.0.0.1:8765/health`
   shows `"terminal": "ok"`; on the brain, `bridge:<account>` and `mt5_terminal:<account>` are ok.

**Keeping a bridge stopped on purpose.** The watchdog starts an enabled bridge that went down with its terminal's
stop. It leaves alone a bridge stopped while its terminal kept running. To keep a bridge down across a terminal
restart, stop the watchdog timer too, or `sudo systemctl disable goldbot-bridge@<account>`.

**Rehearsal.** On the next attended box upgrade (0.5), market closed: after the install, read
`journalctl -u goldbot-mt5-terminal@<account> | grep mt5-liveupdate` after the next broker build push, or replay the
hook with `apply` on a copy as in step 3. Record the result in the deploy note.

### Cold-restart test of the saved login (MT5 box)

This tests that the terminal comes back logged in after a full reboot, with no help from you. Plan:
docs/proposals/2026-10-mt5-terminal-lifecycle.md section 2. Only run it when all of these hold: you can be reached
(Telegram, and the VNC tunnel ready), the market is closed, it is outside London and New York hours, the book is
flat, and the engine is stopped. Do not run it on a classifier Friday or a clock-change Sunday. The new units must be
installed by an approved deploy first.

**Back up `Config/` first.** It holds the saved login. Keep the copy on the MT5 box only, never off-box:
```bash
sudo -u mt5 -H sh -c 'umask 077; mkdir -p ~/config-backup && chmod 700 ~/config-backup && cp -a ~/.wine/drive_c/MT5/ICMarkets/Config ~/config-backup/'
```
Rules for this copy:
- It stays owned by `mt5` in that 0700 directory, which is outside `/opt/goldbot` and outside anything that is synced
  or backed up.
- Never copy it off the box: no scp, no upload, no cron job.
- Never paste its contents, or a hash of it, into an issue, a comment or a chat.
- Delete it (`sudo -u mt5 -H rm -rf ~/config-backup`) once the test has passed, or keep it only there.

Steps (record only states and times):
1. Record the starting state. `systemctl is-active goldbot-xvfb goldbot-mt5-terminal@icm-demo goldbot-bridge@icm-demo`,
   `pgrep -c -u mt5 -f terminal64.exe` (expect 1), `curl -s 127.0.0.1:8765/health` (expect `"terminal": "ok"`), and
   `free -m` for memory and swap.
2. `sudo reboot`. Start a timer.
3. **Pass within 10 min**, all of these:
   - xvfb, the terminal and the bridge are all active, and exactly one terminal64.exe runs;
   - `/health` shows `"terminal": "ok"`;
   - on the brain, `bridge:icm-demo` and `terminal:icm-demo` are ok;
   - Telegram showed the down alert within 6 min, followed by the recovery.
4. `sudo systemctl kill -s KILL goldbot-mt5-terminal@icm-demo`. The terminal must come back within its backoff, the
   bridge must re-attach, and there must still be exactly one terminal. Record the times.
   **Which unit owns wineserver, and does exit 76 loop?** These steps check both:
   - Run `systemd-cgls -u goldbot-mt5-terminal@icm-demo` and `systemd-cgls -u goldbot-bridge@icm-demo`, and record
     which unit lists `wineserver`. The first Wine process to start launches it, so normally that is the terminal
     unit. If it is the bridge's, then stopping the bridge (and so every exit 76) also kills the terminal's Wine. Write
     that down as a finding.
   - `sudo journalctl -u goldbot-bridge@icm-demo -b | grep -c "launched .* MT5 terminal"` should print 0. Also check
     that `systemctl show -p NRestarts goldbot-bridge@icm-demo` does not keep rising over 5 minutes.
   - If exit 76 repeats (the bridge launches a terminal, is stopped, and launches one again), stop the bridge, run
     `sudo systemctl restart goldbot-mt5-terminal@icm-demo` (the bridge starts again behind it), and open a postmortem.
5. **Hardening check.** `goldbot-mt5-terminal@.service` carries `NoNewPrivileges=yes` and `PrivateTmp=yes` commented
   out. They stay off until this step shows the terminal still works with them under Wine. Enable them one at a time
   with a drop-in (`sudo systemctl edit goldbot-mt5-terminal@icm-demo`), then
   `sudo systemctl restart goldbot-mt5-terminal@icm-demo`. Pass when, within 5 min, the terminal and the bridge are
   active and `/health` shows `"terminal": "ok"`. `PrivateTmp=yes` is the likely failure: the terminal gets its own
   `/tmp`, so it also gets its own wineserver socket and the bridge cannot attach. If either key fails, remove the
   drop-in and restart. Record pass or fail for each key; the unit file is changed only through a PR.
6. Write up the result in `docs/incidents/`. Record unit states and times only. Never include the login, the server
   name, a hostname, or any VNC or tunnel details.

**If the login is lost** (`terminal: not_logged_in`):
1. Stop the watchdog timer.
2. Log in over VNC (0.3), or restore the copy:
   `sudo systemctl stop goldbot-mt5-terminal@icm-demo`, then
   `sudo -u mt5 -H cp -a ~mt5/config-backup/Config/. ~mt5/.wine/drive_c/MT5/ICMarkets/Config/`, then start the
   terminal unit again.
3. Reboot once more.
4. If the login is lost again, disable the terminal unit, start the terminal the old way and open a postmortem.

Finish well before Sunday's open.

**Installing on a box set up before the watchdogs.** `goldbot-deploy` does not reinstall units:
- Brain: install `goldbot-engine@.service` from root's own clone at the deployed commit (as in 0.4), then run
  `sudo systemctl daemon-reload` and restart the engines.
- MT5 box: from the same clone, install these: the two `goldbot-bridge-watchdog@` units,
  `goldbot-mt5-terminal@.service`, the new `goldbot-bridge@.service`, and the `goldbot-bridge-watchdog.sh` and
  `goldbot-bridge-probe.sh` scripts as `/usr/local/sbin/goldbot-bridge-watchdog` and
  `/usr/local/sbin/goldbot-bridge-probe` (root-owned, 755). Then run `sudo systemctl daemon-reload`. Stop any terminal
  started by hand, run `sudo systemctl enable goldbot-mt5-terminal@icm-demo`, and restart the bridge (the terminal unit
  starts first). Finally run `sudo systemctl enable --now goldbot-bridge-watchdog@icm-demo.timer`.
- Then set the rollback floor (`/etc/goldbot/rollback-floor`, 0.5) to the watchdog commit. A new brain gets it from
  the bootstrap, which writes the bootstrap commit there when no floor exists. Why it matters: under `Type=notify`,
  an older release never reports ready. It still starts and trades for up to 15 min, until `TimeoutStartSec`. Then
  systemd stops it with SIGTERM and starts it again, over and over. Every cycle restarts the engine in the middle of
  whatever it was doing, and `systemctl restart` (and so a deploy) waits up to 15 min and then fails.

### Broker reconciliation (`reconcile:<account>`)

One check per account, the worse of two daily reports: the feed check (`feed_reconcile`, the engine's 1m bars against
the broker's) and the broker ledger (`broker_ledger`). The feed part:

* **warn** "engine bars missing for N of M broker minutes (... a coverage gap, not a price fault)": the engine was
  stopped (a deploy, a restart, terminal login work) or not collecting for those minutes. Nothing to fix in the data;
  `engine:<account>` and `engine_loop:<account>` show whether it runs now. It clears with the next weekday run.
* **warn** "N of M broker minutes missing while the engine was up (loop heartbeat): a bridge or feed outage": the
  engine ran but the bridge or the terminal served no ticks for a few minutes (icm-probe 2026-12-09: three ~4-minute
  `BridgeUnavailable` / ReadTimeout stalls). Not a price fault: the finding SRE-VANTAGE-STALE
  (`reconcile_price_ok`) reads price faults only. dq_events `reconcile_missing_engine` has the first minute; read
  `journalctl -u goldbot-engine@<account>` around it and the MT5 host's bridge journal for the same minutes.
* **warn / fail** "divergence X% over N engine minutes": engine prices more than 2 points outside the broker's M1
  minute range (a price the broker never quoted that minute, or a feed shifted in time), or engine bars the broker
  does not have, while the engine ran (fail above 5% with at least 60 minutes compared). "N closes inside the broker's
  minute range but off its close (sampling, not graded)" is informational and listed last: the engine polls
  `last_tick`, so its close is the last tick it saw, often a few hundred ms before the broker's last tick of the
  minute (about 20% of minutes, up to ~$0.90). Compare the feeds before trusting new signals. The minute either side of an engine stop is not compared; many such minutes
  (over 5% of matched warns, over 20% fails) mean the engine restarted again and again: read its journal.
* **fail** "engine bars missing ... while the engine was up (loop heartbeat): a stalled feed": the engine ran but
  stored no bars for most of its run. Check `bridge:<account>`, the MT5 terminal's connection and the engine log,
  then restart the bridge and the engine.
* **fail** with "the engine stored no ticks in the window": the engine collected nothing for a whole trading day.
* A note "broker M1 back-fill ..." (and a `reconcile_backfill_failed` warning in dq_events): besides its 24 h check,
  each run re-pulls, newest day first, any day of the last 7 whose stored broker M1 (`bars_1m_broker`) has holes (a
  missed or late run, a short broker reply), one bridge call per day within 2 minutes per account. It is never
  graded. A failed call is tried again the next weekday run; nothing to do unless it repeats (check `bridge:<account>`).

#### Broker M1 capture guard (D-1 fallback (ii), ADR 0105)

The gold confirm forward window grades Dukascopy against icm-demo's own M1 (`bars_1m_broker`, filled daily by
`feed_reconcile`). Two health checks guard it, and neither masks the other:

* `learning:broker_m1_capture` **fail**: icm-demo holds fewer than 60 % of a due session day's 1,380 minutes. A day
  is due from 23:50 UTC; weekends and CME metals full closures are never due. Recover on the brain:

  ```
  sudo -u goldbot sh -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.run m1-backfill icm-demo --days 3'
  ```

  then wait up to 15 min (the check caches its read). A day the terminal no longer serves stays missed: that month
  grades C (ADR 0105 (ii)).
* `learning:broker_m1_copy` **fail**: a closed month's copy in raw/broker_m1/icm-demo/ is missing more than 5 days
  after month-end (the next `broker_m1_copy` run at 23:55 UTC on weekdays writes it), or a file no longer matches
  SHA256SUMS (find out why before anything else: a closed month freezes at day 8 after month-end and any rewrite
  after that is logged in rewrites.jsonl). A crash between the Parquet replace and the SHA256SUMS write leaves exactly
  this mismatch: delete that month's file (`raw/broker_m1/icm-demo/icm-demo_m1_<YYYY-MM>.parquet`) and let the next
  `broker_m1_copy` run rewrite it (after day 8 the rewrite is logged with its new sha256).
* After a back-fill in days 6-7 of a new month (an `m1-backfill` that reaches the previous month), run
  `broker_m1_copy` before day 8, so the frozen copy carries the back-filled minutes.
* After a restore: raw/ is not in the backup. Rebuild raw/broker_m1 from the restored store by letting the job run, or
  run `broker_m1_copy` by hand. A frozen month that is rewritten gets a new sha256 and a rewrites.jsonl entry, and a
  grade uses only the sha recorded in its tiers rows. No fallback-(ii) grade reads a month before day 8
  (`broker_capture.frozen_copy_for_grade` refuses).

#### Broker M1 back-fill by hand (`m1-backfill`)

The nightly discovered-arm read needs the broker's M1 to cover each decision's whole window (a 4h arm: about 42
trading days) with no hole over 2 h of open minutes, else the arm stays unverified (`no_broker_coverage`). The nightly
run only reaches back 7 days, so after an outage longer than that, and once to fill the history from before the
back-fill existed, run on the brain:

```
sudo -u goldbot sh -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.run m1-backfill --all --days 100'
```

Read-only on the broker (one call per UTC day with holes, 1 s apart; `--pause-s` changes it), safe next to the
running engine and scheduler, and safe to run again: it writes only minutes not stored yet (each with its write time),
and a day already stored is never asked again. One line per account: minutes added, days pulled, the first stored
minute and the longest hole left. A hole left at the start means the terminal does not serve M1 that far back (its
"Max bars in chart" setting, or the broker's history); `broker-history-depth <account> --tf 1m` shows how far it
goes. Exit 1 when a call failed: run it again.

The ledger part:

* **warn**: a position differs between goldbot and the broker. `missing` means the broker has it (open, or closed by
  its deals) and goldbot has no record; `extra` means goldbot has a record the broker knows nothing of; `mismatch`
  names the field (side, lots, entry or exit price, P&L, P&L currency). Also warns on broker adjustment deals (a
  charge, correction, bonus or interest), on an unreadable orders or closed-trade file, and when the last report is
  more than 48 hours old.
* **fail**: the balance moved by more than the tolerance beyond what the day's deals explain (trade P&L, commission,
  swap, fees, deposits and withdrawals). Something changed your balance that the deal history does not show. Compare
  with the broker's statement before the next trade.

The health reason gives counts only. To see the amounts, run this on the brain:

```bash
sudo -u goldbot /opt/goldbot/.venv/bin/python -m goldbot.ops.ledger show <account> --state /opt/goldbot/state
```

It prints the latest report, the daily snapshots and the deposits and withdrawals of the last 31 days (`--days N` for
more). It opens `aux.db` read-only, so it is safe to run while the services are up. The output contains your
balances, so keep it off GitHub.

The first run is a baseline with nothing to tie out against. Its deposits are listed with `"baseline": true` because
they are already in the opening balance. A balance operation marked `"follows_cancel": true` may be the broker
reversing a cancelled deal, not a deposit or withdrawal of yours; check the broker's statement. Nothing here trades:
the job only reads the account, the positions and the deal history.

### Broker tick record (`ticks:<account>`)

The daily `tick_record` job asks the terminal (`copy_ticks`, read-only, through the scheduler's bridge connection) for
every tick of each closed server day. It runs only while gold is closed, because the bridge answers one request at a
time and the engine's orders must never wait behind it. It pulls in small pages with a pause between them. It stops
(and the day is pulled on a later run) if a page takes over 2 s, the run takes over 5 minutes, or the market is about
to reopen. It writes one file per server date to `state/ticks/<account>/<date>.parquet`,
with `index.json` beside it (rows, London/New York ticks, median spread, size and sha256 of each file). Only the
account label (for example `icm-demo`) is in the paths and files. A busy day is under 1 MB (about 0.6 MB per 50,000
ticks), so 240 days is about 150 MB an account; the files are included in the nightly backup because the terminal
cannot give old days back. **warn** "thin day (< 1000 London/NY ticks ...)": on a market holiday this is expected (it
is what the H-A check measures); on a normal weekday check `bridge:<account>` and the terminal's connection, then
delete that day's `.parquet` file so the next run pulls it again (only within the 7-day back-fill). **warn** "newest
recorded day is N days old": the job is failing; read `job:tick_record` in the health report. Nothing here trades,
and the engine does not read these files. Research reads them with `goldbot.data.ticks.load_day("icm-demo",
"2026-11-26", state_dir="state")`, which refuses a file whose sha256 no longer matches the index.

### Currency rollout (one time: the update that brings currency-correct sizing, BACKLOG 28/25/29)

On the two Oracle VMs follow the ordered rollout in [docs/deploy/2026-10-batch.md](deploy/2026-10-batch.md) instead (MT5 box first, aux.db rollback, minimum-lot setting, gap-week clock check).

Engines now publish their deposit currency and the supervisor halts every account when running engines disagree
(`mixed_account_currencies`). Do this update with every engine stopped, not engine by engine:

1. Stop all engines (`nssm stop goldbot-engine-icm` and `nssm stop goldbot-engine-vantage` on Windows; `sudo systemctl stop goldbot-engine@icm-demo` on the Oracle brain), then the supervisor.
2. Delete `state\engine_<account>.json` of every account that will not run (with this release `vantage-demo` is
   `enabled: false` in `config\accounts.yaml`). A file older than 60 s does not trigger the currency halt, and if
   its currency differs (or is missing) its money is not summed, but its open lots still count as exposure and the
   health check warns about it until you delete it.
3. Deploy (`vps_update.ps1`, below).
4. Start the supervisor, then all engines together.
5. Check `state\supervisor.json`: `"halt": false` and `"currencies": {"icm-demo": "GBP"}`. If it shows
   `mixed_account_currencies`, the health check names the offending file.

### Approval card money rollout (one time: proposals carry the account-currency risk)

From this update the engine writes new fields on every proposal (currency, risk in the account currency, the
minimum-lot note). Proposal records refuse unknown fields, so an old Telegram or API process cannot read a
new-format proposal: it would never show it, and the proposal would expire unseen. Restart the three together, with
the engine last, so no new-format proposal is written while an old reader runs:

1. Stop the engines first (`nssm stop goldbot-engine-icm-demo`, and any other engine), then `goldbot-telegram` and
   `goldbot-api`. On the Oracle brain: `sudo systemctl stop 'goldbot-engine@*'`, then the telegram and api units.
2. Deploy (`vps_update.ps1`, below; it already stops engines last and starts them after the other services).
3. Start `goldbot-api` and `goldbot-telegram`, check both are running, and only then start the engines.
4. Rolling back: stop the engines first again, so an old engine never runs beside a new reader and the reverse.

`vps_update.ps1` follows this order on its own; the steps matter when you restart services by hand.

### Server clock (US-EU DST gap weeks)

MT5 stamps every tick, bar and deal in the broker's *server time*; `server_tz` in `config/accounts.yaml` converts it
to UTC. Two clocks are in use: `Europe/Athens` (UTC+2/+3, switching on EU dates) and `NY+7` (UTC+2/+3, switching on
US dates: "midnight = 5 pm New York"). IC Markets documents the NY+7 clock. They agree except in the gap weeks,
when a wrong zone shifts the session table, the rollover gate, the Friday 21:30 weekend rule and every timestamp by
one hour. The `server_clock:<account>` health check measures it: it reads the broker's latest tick, compares it
with this server's UTC clock and fails (Telegram alert) when they differ by more than 5 minutes while gold trades.
Over a weekend it says "market closed: not measured", which is fine.

Next gap trading days (check on one of them, during market hours):

| Gap | Trading days | NY+7 | Europe/Athens |
| --- | --- | --- | --- |
| Oct/Nov 2026 | Mon 26 Oct - Fri 30 Oct 2026 | UTC+3 | UTC+2 |
| March 2027 | Mon 15 Mar - Fri 26 Mar 2027 | UTC+3 | UTC+2 |
| Oct/Nov 2027 | Mon 1 Nov - Fri 5 Nov 2027 | UTC+3 | UTC+2 |

The engine runs the same comparison on every account refresh and refuses entries while it fails (gate reason
`server_clock_mismatch`, plus `tick_from_future` when ticks are stamped more than 10 s ahead of this server's
clock); exits (stops, time exits, the weekend rule, the kill switch) are never held back by it.

Three rules look at the broker's clock; each owns one case (all block entries only):

| Rule | Measures | Owns |
| --- | --- | --- |
| `clock_skew` (data-quality error) | rolling median of broker tick time minus this server's clock over 120 new ticks; blocks beyond 10 s | a broker or host clock drifting by seconds (bars would close before their last ticks) |
| `tick_from_future` | the latest tick alone, more than 10 s ahead | a sudden jump ahead (wrong zone, clock step) before the median catches up; the same 10 s threshold, so a few seconds fast never trips it |
| `server_clock_mismatch` | the latest tick against the configured `server_tz`, over 5 minutes while gold trades | a whole-hour zone error (the DST gap weeks) or a host clock far off; names the zone when the other known zone explains it |

Steps on the brain (or the VPS), on a gap day while the market is open:
1. `goldbot run preflight` first: its `time_sync` line must be ✅ (chrony synchronised); a host clock that is off
   reads as a mismatch too. Then `goldbot run health` (or `python -m goldbot.ops.run health`) and read the
   `server_clock:<account>` line. `ok ... server clock UTC+3 matches NY+7` means the configured zone is right.
2. `fail ... server clock reads UTC+3, which is NY+7 now, but Europe/Athens gives UTC+2 (US-EU DST gap week)`
   means the zone is wrong. Any other `fail` ("no known server zone explains it: host clock or feed") is NOT a zone
   problem: check the host clock (`chronyc tracking` on the brain, `w32tm /query /status` on Windows; the offset must
   be well under a second) and the feed. Cross-check by eye: the MT5 terminal's Market Watch shows the server time;
   subtract the real UTC time (`date -u` on the brain).
3. Fix a wrong zone: set `server_tz` for that account in `config/accounts.yaml` to the zone the broker runs (`NY+7`
   or `Europe/Athens`) on the brain AND on the MT5 box (the bridge converts with its own copy; preflight's
   `bridge_server_tz` line blocks when the two differ), commit it, deploy, then restart the bridge and the engine.
   Run `goldbot run health` again until the line is `ok`.
4. Set `NY+7` only on a gap day when the probe has shown UTC+3 against Athens' UTC+2 (step 2), never on the
   research alone. Outside the gap weeks the two zones are identical and nothing can be learned.

`goldbot run preflight` runs the same measurement (`server_clock`, blocking on a measured mismatch).

### Entry windows (reopen, holidays, tier-2 news)

Three entry windows (BACKLOG 17/18, `goldbot/risk/windows.py`), each off until adopted in `risk.reopen`,
`risk.holidays` and `risk.blackout.tier2`. The engine publishes them in `windows` in `engine_<account>.json`; the
dashboard's Entry status and Telegram `/status` name them. Entries only: exits never read them.

| Code | Meaning | Clears |
|---|---|---|
| `reopen_window` | Just after the daily reopen (`after_daily_reopen_min`) or the weekly open (`after_monday_open_min`), read from the broker session table. Also raised when the session table cannot be read (fail closed). | By itself at the end of the window. |
| `holiday_thin` | Today's broker server date is on the holiday list (`config/holidays_cme_metals.yaml`). | By itself at server midnight of the first unlisted day. |
| `tier2_blackout` | Within `before_min` / `after_min` of a second-tier US release in the live calendar. | By itself `after_min` after the release. |
| `calendar_unavailable` | An enabled calendar window (the tier-1 news window included, on every account) has nothing to judge by: the economic calendar's newest fetch is older than 7 days or does not cover the next 24 h, or the holiday list is missing, unreadable or does not cover today. | When the calendar fetch runs again (Feeds tab; `calendar_unavailable_reason` in the engine state says which), or when a holiday list with a new `version` covering today is deployed. Health (`check_entry_windows`) warns 90 days before the list runs out. |

### Bridge compatibility

The brain and the MT5 box are deployed separately (BACKLOG 42). The bridge reports on its unauthenticated
`GET /health` its `server_tz`, protocol `api_version` and `min_compatible`, the `methods` it serves and the commit it
runs; nothing there is a secret. The brain reads at most 64 KiB within a 5 s total deadline. The engine starts with
entries refused (`unchecked`) and compares the report with its own at start and every 60 s, on its own thread:

| Verdict | Means | Effect |
| --- | --- | --- |
| incompatible | a method missing, either side's `api_version` below the other's `min_compatible`, another or an invalid `server_tz`, or no report at all (or a body over 64 KiB) | entries refused (`bridge_incompatible`); health `bridge_compat:<account>` FAIL (Telegram); preflight `bridge_compat` blocks. Exits, closes and the kill switch are unaffected |
| commits differ | both boxes compatible, different commits (doc-only changes, or a deploy half done) | health warning only, no block, no Telegram |
| unchecked | the engine is starting, has only ever seen `/health` unreachable, or last confirmed the bridge over 5 min ago (a stuck check) | entries refused (`bridge_incompatible`). When the bridge itself answers, health `bridge_compat:<account>` warns "not confirmed" for the first 2 min, then FAILs (Telegram); an ok over 5 min old FAILs at once. The engine replaces a check thread hung over 15 s on its next 60 s tick and every `/health` read has a hard 5 s deadline, so it heals itself; if the FAIL persists, `sudo systemctl restart goldbot-engine@<account>` |
| unreachable | `/health` did not answer after the bridge was confirmed ok | no block by itself (no ticks either, so `stale_data` blocks) until the ok is 5 min old; `bridge:<account>` fails; an earlier incompatible is kept |

**Deploy order: the MT5 box first; brain-first only with a flat book.** From protocol v4 (`MIN_COMPATIBLE = 4`) a new
brain refuses to start against an older bridge: the bridge does not report the account margin mode, which must be
hedging (`engine:<account>` FAILs with "engine refused to start: ... deploy the MT5 box first"; `bridge_compat`
names the version). While the engine is down nothing manages open trades beyond their broker stops, so update the
brain first only when no position is open.

From protocol v5 (`MIN_COMPATIBLE = 5`, ADR 0016: the bridge method `account_positions` and `Position.swap`, used by
the equity cross-check before the 12% kill switch) the two versions start next to each other but refuse entries
(`bridge_incompatible`) until both run v5: a new brain lacks `account_positions` on an old bridge, and an old brain is
below the new bridge's `MIN_COMPATIBLE`. Exits, closes and the kill switch keep running either way. Deploy the MT5
box first and the brain straight after, so the entry pause lasts only the brain's deploy.

BACKLOG 66 (bridge notional ceiling, protocol unchanged at v5): deploy the MT5 box first (the ceiling guards any
brain), then the brain; until the brain is updated, a refusal ("bridge_notional_ceiling: ...", retcode 10006) shows
only in the bridge log on the MT5 box, with no Telegram notice and no "refused by the MT5 box" card.

**Recovery: an order refused by the MT5 box (BACKLOG 66).** The journal's order entry carries the bridge's message:
- `bridge_notional_ceiling: notional X > 6 x equity Y`: the brain sized above 6× this terminal's equity; nothing was
  placed and exits are unaffected. Compare the brain's and the terminal's equity and fx (`curl /health`, the bridge
  log on the MT5 box), and check for manual or other-EA XAUUSD positions, since every lot on the symbol counts. Auto
  entries resume at the next bar close.
- `bridge_notional_ceiling: unreadable:<field>`: a terminal read failed and every entry is refused. Check
  `journalctl -u goldbot-bridge@<account>`; if it is stuck, run `sudo systemctl restart goldbot-bridge@<account>`
  (the watchdog also restarts it).
- Repeated refusals mean an engine sizing bug: raise a trading-safety issue and never loosen the ceiling.

**Rollback order: roll back the brain first, then the MT5 box** (the reverse of a deploy), so no step leaves a newer
brain next to an older bridge.

Fix (the MT5 box first, always, when a release adds a bridge method):
1. On the MT5 box: `sudo goldbot-deploy <sha the brain runs>`, then `sudo systemctl restart goldbot-bridge@<account>`.
2. On the brain: `curl -fsS http://127.0.0.1:8765/health ; echo` shows `api_version`, `min_compatible`, `methods`,
   `commit`;
   `goldbot run preflight | grep bridge_compat` must be ✅.
3. The engine picks the new verdict up within 60 s (no restart needed); `goldbot run health | grep bridge_compat`.

A developer who adds, removes or changes a bridge method (its signature on `RemoteBroker` or `MT5Broker`, or a wire
record's fields) bumps `API_VERSION` in `goldbot/execution/bridge.py`, and `MIN_COMPATIBLE` when older peers can no
longer interoperate (`tests/test_bridge_compat.py` pins both to `protocol_digest()` and fails otherwise), and says
"deploy the MT5 box first" in the PR. The Telegram "New version ready" offer warns when an MT5 box runs an older
commit than the one offered.

After an MT5 deploy that changed no bridge file (ADR 0094) the bridge keeps running its older commit on purpose.
`bridge_compat:<account>` then says `commits differ ...: no bridge file differs (ADR 0094)` and is ok (the brain asks
its own git). A plain `commits differ` warning means a bridge file differs: the box is behind. Deploy it in the daily
break, or with `--now` if the change is a safety fix.

### Bridge port held (bridge exits 77)
Since 2026-11-20 (audit debt 1, the 11-04 icm-demo outage mode) a bridge whose port is still held when it starts (the
old process, or Wine's server still holding that process's socket) retries the bind with a doubling wait for up to 30 s.
The journal shows `bridge port <port> in use (try n): retrying`. It then exits 77 with
`bridge port <port> still in use after 30 s ... RUNBOOK 'Bridge port held'`. systemd starts it again 10 s later, so a
port that frees itself recovers on its own. The bridge watchdog restarts the terminal unit after
`GOLDBOT_BRIDGE_ATTACH_RESTARTS` (3) unsettled bridge restarts while the terminal has been up 10 min. That
restarts Wine's server and frees a port it held, so step 3 below usually happens without you. If it does not,
`bridge:<account>` FAILs on the brain after 5 min and is told at once. On the MT5 box:
1. `sudo ss -ltnp 'sport = :8765'` (the port from `goldbot-bridge-watchdog@<account>`'s unit) shows who holds it.
2. A stray `python.exe` of the bridge: `sudo systemctl stop goldbot-bridge@<account>`, check it is gone (`pgrep -af
   'goldbot.ops.run bridge'`), then `sudo systemctl start goldbot-bridge@<account>`.
3. `wineserver` holding it: restart the terminal unit, which restarts the bridge with it:
   `sudo systemctl restart goldbot-mt5-terminal@<account>`. The terminal logs in again from its saved login.
   Do it with the book flat or at the weekend if you can. Exits rest with the broker meanwhile.
4. Check `systemctl show -p NRestarts goldbot-bridge@<account>` stops rising and `goldbot run health` on the brain shows
   `bridge:<account>` ok.

### Order lane and close priority (BACKLOG 135, protocol v7)

From protocol v7 (ADR 0056) the bridge accepts requests concurrently and gives the terminal one call at a time from a
priority queue: closes and stop changes first, then `/health`, then reads, then entry orders. A request whose client
went is never run, a read queued past its client's timeout is dropped (504), and an entry queued past 10 s is refused
stale (409). With an account's **order lane** on (`order_lane: true` in `config/accounts.yaml`), the bridge starts a
child process (`goldbot run bridge-order-lane <account>`, never started by hand) with its own terminal connection that
sends entries only, so ticks, closes, the Friday cut and the kill switch keep flowing while the terminal sends one.
`/health` reports `order_lane`: `off`, `starting`, `separate` (up), or `down` (it failed or lost an order; entries are
back on the shared connection until the bridge restarts).

| Bridge | Exit delay with an entry in flight | Live account |
| --- | --- | --- |
| v6 | the entry's hold plus a 2 x 10 s read cycle (about 45-55 s at 35 s) | entries refused (`bridge_incompatible`, "a live account needs v7") |
| v7, lane off | the entry's hold plus one engine pass (about 36 s at 35 s) | entries refused (the lane must be up; ADR 0056 amendment 1) |
| v7, lane `separate` | under 5 s | allowed; a lane `down` FAILs health on any account |

**Deploy (protocol v7).** `MIN_COMPATIBLE` stays 5, so a v6 brain and a v7 bridge work together either way round. Do
the MT5 boxes first anyway, one at a time, and the brain last. Each box's bridge restarts (about 15 s with no ticks;
the broker-side stops cover open positions), so pick a quiet minute or a flat book. Claude runs every step; nothing
needs the owner.
1. CI is green on main for the commit `<SHA>` that contains this change.
2. For each MT5 box (`goldbot-mt5` = icm-demo, `goldbot-mt5-probe` = icm-probe, `goldbot-mt5-vantage` = vantage-demo):
   `ssh -F ~/.ssh/goldbot.conf -o BatchMode=yes <box> sudo goldbot-deploy <SHA>`. The deploy restarts
   `goldbot-bridge@<account>`, watches it for 90 s and rolls back by itself if it restarts again. No new package and
   no new unit: `goldbot-deploy` is all it needs.
3. Check each box: `ssh -F ~/.ssh/goldbot.conf -o BatchMode=yes <box> curl -fsS http://127.0.0.1:8765/health`
   shows `"api_version": 7`, `"order_lane": "off"` and `"terminal": "ok"`.
4. The brain: `ssh -F ~/.ssh/goldbot.conf -o BatchMode=yes goldbot-brain sudo goldbot-deploy <SHA>` (or the Telegram
   Deploy). Then `goldbot run health | grep -e bridge_compat -e 'bridge:'`: every account ok (commits equal).
5. Soak for 4 h: `journalctl -u goldbot-engine@<account> --since -4h | grep -c tick_error` stays 0 on every
   account, and the bridge log shows the queue at work without errors:
   `ssh ... <box> journalctl -u goldbot-bridge@<account> --since -4h | grep -c "not run"` (abandoned reads dropped, normal)
   and `... | grep -c "queue worker error"` (must be 0).

**Turn the lane on (one demo box at a time; vantage-demo first, its entries are the slowest).**
1. Memory first: the lane is a second Wine Python (about 150-250 MB). `ssh ... goldbot-mt5-vantage free -m` must show
   at least 400 MB available; else stop and raise it with the SRE (the box is 2 GB).
2. Before: on the brain run `python scripts/bridge_latency_probe.py vantage-demo --minutes 60` (read-only, last_tick
   every 0.5 s) while the engine trades. Expect slow reads (over 1 s) at the times of entries.
3. A one-line change on a branch: `order_lane: true` under `vantage-demo` in `config/accounts.yaml`, through CI and
   merged as usual; deploy it to the vantage box only (step 2 of the deploy, with the new `<SHA>`), then the brain.
4. On the box within 2 min: `/health` shows `"order_lane": "separate"` and `"terminal": "ok"`; exactly one terminal:
   `ssh ... goldbot-mt5-vantage pgrep -c -u mt5 -f '[t]erminal64[.]exe'` prints `1`; two Python processes in the
   bridge unit: `systemctl status goldbot-bridge@vantage-demo` lists the bridge and `bridge-order-lane`.
5. After: `python scripts/bridge_latency_probe.py vantage-demo --minutes 240`. PASS: no read over 1 s at the time of
   any entry in the engine journal (`order_late` or a fill), and `/health` stayed `ok` throughout (no `not_running`).
   This is the drill that shows the MT5 terminal under Wine serves two connections at once; until it passes, no
   account counts as having the 5 s bound.
6. The kill-switch drill (live-readiness L10) on this box: flatten a demo position while an entry is in flight; the
   close lands within 5 s (`gate-evidence` records it).

**Rollback.** The lane: set `order_lane: false` (or remove the line), merge, deploy the box. A box whose `/health`
shows `not_running` or restarts after the lane came up: `sudo systemctl stop goldbot-bridge@<account>`, then the
lane rollback, then start it again. Protocol v7 itself: the brain first (`sudo goldbot-deploy --rollback <previous
SHA>`), then each box; on demo either order works (MIN_COMPATIBLE 5). A live account refuses entries on a v6 bridge,
by design.

### Updating the VPS to a new version

```powershell
cd C:\goldbot
.\goldbot\ops\vps_update.ps1 -Ref main
```

The script saves a health baseline (`logs\health_before.json`), fetches, stops the services (inputs first, engines
last), checks out the new commit, reinstalls `.[live]`, rebuilds the dashboard if `web/` changed, starts the
services (supervisor first, engines next) and runs the health check again (`logs\health_after.json`). On any new
fail it rolls back to the previous commit. Exit codes: 0 healthy, 1 rolled back, 2 the rollback is unhealthy too.

* It refuses while a scheduler job is running (Saturday 06:00-13:00 UTC is the retrain); `-Force` overrides.
* Proposals open during an update expire. Positions keep their broker-side stop and target while engines are down.
* If the new commit changes `config/accounts.yaml` or `config/settings.yaml` that you edited on the VPS, the
  checkout fails and the script restores the old version untouched: merge those files by hand.
* Rolling back to a version from before the agent/scheduler/outbox bookkeeping moved into `state\aux.db`
  (2026-10-10): the new version keeps `scheduler.json`, `agent_spend.json`, `telegram_outbox.json` and
  `agent_runs.jsonl` up to date, so the old version carries on where it left off, and the new version merges what
  the old one wrote when you update again. The old version's dashboard would refuse the newer `aux.db`, so the
  script steps `aux.db` back from schema 5 to 4 by itself when it installs such a version (rows kept; the next
  update re-applies 5). Only if you check out an old version by hand, stop the services and run the same step:

  ```powershell
  cd C:\goldbot
  foreach ($s in "goldbot-scheduler","goldbot-news","goldbot-api","goldbot-telegram","goldbot-supervisor","goldbot-engine-icm","goldbot-engine-vantage") { nssm stop $s }
  .\.venv\Scripts\python.exe -c "import sqlite3; c = sqlite3.connect(r'state\aux.db'); v = c.execute('SELECT MAX(version) FROM schema_version').fetchone()[0]; assert v == 5, f'schema {v}: do not run this'; c.execute('DELETE FROM schema_version WHERE version = 5'); c.execute('PRAGMA user_version = 4'); c.commit()"
  ```

  It refuses unless the file is at schema 5. Later versions record which older versions can still open the file,
  so this step is not needed again for changes that only add tables.
* **aux.db schema 6 (email sign-in links, 2026-10-11) cannot be stepped back to 4.** Schema 6 only adds tables, so
  every release from state-store step 3 on (commit 596386d, 2026-10-10, schema 5 or later) opens a schema 6 file as
  it is. A release from before step 3 knows only schema 4. The updater and `goldbot-deploy` refuse to install such a
  release ("aux.db is at schema 6 ... no step-back is known; nothing changed"), and the one-liner above refuses too.
  Do not delete schema_version rows by hand to get round it. Roll back to a release from 2026-10-10 or later, or ask
  a Claude session for a 6 -> 4 step-back.
* The script stops the scheduler first and checks again that no job started in between; if one did, it was
  interrupted by the stop: the script starts the scheduler again, stops nothing else and refuses the update.

### MT5 terminal chart: retired (owner 2026-11-02)

The dashboard no longer shows the MT5 chart picture or key levels (owner: "key levels and all indicators are for the
system to learn from and know about and improve on, not for charts to display"): `GET /api/chart/mt5`,
`goldbot/api/mt5_crop.py` and `GET /api/key-levels` are gone; the engine still computes its key zones for the
strategies. Where the capture was installed, turn it off (it also frees memory on the 1 GB MT5 box):
`sudo systemctl disable --now goldbot-chart-fetch.timer` (brain) and `sudo systemctl disable --now goldbot-chart-capture.timer`
(MT5 box); delete the `goldbot-chart` line from `/home/mt5/.ssh/authorized_keys`
(`sudo -u mt5 sed -i '/goldbot-chart/d' /home/mt5/.ssh/authorized_keys`) and `sudo rm -f /usr/local/libexec/goldbot/goldbot-chart-*.sh`.
The last captures left in the brain's state are never read again. The scripts in `goldbot/ops/linux` stay until the SRE
lane retires them.

### Multi-instrument MT5 boxes (bridge protocol v10)

An account that names `instruments` (config/accounts.yaml, demo only; a live or observe-only account always serves its own
gold alone) has its bridge select that list into Market Watch at start (`goldbot/execution/market_watch.py`). A symbol the
terminal lacks is logged (`not in Market Watch ... not served`) and skipped: gold keeps trading, that symbol's entries are
refused by the engine, its exits still close. Before the instruments go on a box:

1. Market Watch: after the bridge restarts, the terminal's Market Watch lists the account's gold and every instrument of its
   list (icm-probe: 19 + XAUUSD; vantage-demo: 7 + XAUUSD+). `journalctl -u goldbot-bridge@<account> | grep "not served"` is empty.
2. Max bars in chart: MT5 Tools > Options > Charts > "Max bars in chart" = 100000 on every multi-instrument terminal
   (icm-probe: 952 MB RAM; the default "Unlimited" lets 20 symbols' histories fill it).
3. Swap on icm-probe (deploy check, SRE): `swapon --show` lists a 1-2 GB swapfile and `free -m` shows it; if not,
   `sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile` and add
   `/swapfile none swap sw 0 0` to `/etc/fstab`. Then watch the terminal's peak RSS during one cold history pull
   (`ps -o rss= -C terminal64.exe` every few seconds); it must stay well under the box's memory.
4. Symbol check per symbol: `python -m goldbot.ops.symbol_check <account>` prints the account's gold, then one line per
   instrument (`ok` or its problems: not listed, symbol_info failed, trading disabled, contract size / digits / minimum lot /
   lot step / profit currency / triple-swap day differing from config/instruments.yaml) and `note:` lines where the hours the
   broker quoted the symbol over the last 8 complete days differ from its session profile (reported only: the engine trades where
   both are open). Every problem is fixed (or the instrument stays `enabled: false`) before the account trades it.
5. Health: `symbols:<account>` appears once the engine reports its symbols; WARN names a symbol whose terms are not loaded,
   whose swap is not priced (`swap not priced: entries refused, exits still close`) or whose feed is stale (its entries
   refused, exits still close). `quote_age:<account>` (told on Telegram) WARNs when gold's book or a book holding a
   position has a quote older than `risk.stale_tick_seconds` while its own session is open (incident 2026-11-18/19):
   read `journalctl -u goldbot-engine@<account>` for `ticks_many: ... came back as a backlog` and check the bridge.
6. CPU budget (incident 2026-11-02): with every book on, `cat /proc/pressure/cpu` on the box must show `some` avg300
   under 20 % (`vmstat 5 6`: steal under 20 %). Measure it after any change to the account's book list. Over budget:
   see "Bridge contention on an MT5 box" below.

### Bridge contention on an MT5 box (incident 2026-11-02)

One terminal serves every call of an account one at a time (the MetaTrader5 package is not thread-safe). On a box
without CPU headroom the calls queue: reads time out on the brain (`ReadTimeout`, `BridgeUnavailable`), engine passes
take tens of seconds, entries come late. Closes and stop changes still go to the front of the queue (BACKLOG 135), and
every position keeps its broker-side stop.

**Detection.**
- `bridge_compat:<account>` WARNs "terminal contended: calls waited up to N s for it and M held it over 2 s in the
  last 5 minutes" when a call waited 10 s or more, or 10 or more calls held the terminal over 2 s.
- The bridge journal names each slow call: `journalctl -u goldbot-bridge@<account> --since -15min | grep "held the
  terminal"` (method, seconds held, requests still waiting).
- On the box: `curl -s 127.0.0.1:<port>/health` shows `lock_wait_s` and `slow_calls` (absent while no call ran in the
  last 5 minutes). `cat /proc/pressure/cpu` and `vmstat 5 6` show the CPU pressure and steal.
- A deploy on the box that rolls back with `did not answer GET /health`, and then logs `failed` with `not answering
  GET /health after the rollback either`: on the probe box this is CPU, not code (the old version starves the same
  way). Check PSI before suspecting the release.

**Budget.** PSI `some` avg300 under 20 %. Measured 2026-11-02: icm-probe on an E2.1.Micro with 20 books 47 % (steal
58-77 %), icm-demo on the same shape with 1 symbol 13-17 %, vantage on E5.Flex (1 OCPU, 1/8 baseline, 2 GB) with 8
books 5 %.

**Recovery**, in order:
1. Do not restart the bridge to "clear" it: a restart on a starved box costs 3-4 minutes without a bridge and the
   queue comes back.
2. Cut the account's book list (`instruments:` in `config/accounts.yaml`, a small PR; demo only) until PSI is under
   budget. Gold, the indices and EURUSD first, as the 2026-11-02 recommendation.
3. Or give the box CPU. That is spending, so the owner decides (approved for the probe box on 2026-11-02, about
   £4.52/month). OCI cannot resize an E2.1.Micro to E5.Flex in place ("hardware series that is not compatible"): try
   `oci compute instance update --instance-id <id> --shape VM.Standard.E4.Flex --shape-config
   '{"ocpus":1,"memoryInGBs":2,"baselineOcpuUtilization":"BASELINE_1_8"}' --force` (the VM restarts; markets
   closed), else build a new E5.Flex box and move the account to it (0.3b), then retire the old one.
4. After either: measure PSI again with every book on, and check `bridge_compat:<account>` is ok.

Protocol: v10 brains and bridges interoperate with v9 either way (`ticks_many` falls back to one `last_tick` per symbol on a
v9 bridge); the bridge's notional ceiling counts every open symbol of the account (6x equity, account-wide).

### Instrument terms file (`state/instruments.db`)

Each non-gold instrument's lot and swap terms per (account, broker symbol) live in `state/instruments.db` (SQLite WAL,
`goldbot/engine/instruments_db.py`). The engine writes a row from the terminal's own `symbol_info` for every non-gold
book on the broker-terms cadence and reads it back (at most every 60 s) before that book's entries. Gold never reads or
writes it: XAUUSD keeps `costs_<account>.json` and `broker_terms_<account>.json`.

- **Backup.** It is in the nightly backup with the other databases (0.6: every `state/**/*.db` is copied with the online
  backup API and integrity-checked); nothing to configure. It holds no history, only the latest terms, so losing a day
  loses nothing.
- **Swap units.** `swap_long_per_lot` / `swap_short_per_lot` are money in the symbol's **profit currency** (column
  `currency_profit`) per 1.0 lot per night, broker sign (negative = you pay). Converted from `symbol_info` only where the
  unit is known: swap mode 0 (disabled) is 0, mode 1 (points) is swap x point x contract size, modes 2 and 3 (base or
  margin currency) as is when that currency is the profit currency and x price when it is the base currency (bridge
  protocol v11 reports `currency_base` / `currency_margin`; an older bridge leaves them unknown). Anything else is stored
  NULL with a `swap_note`, and a NULL swap refuses that symbol's entries (`swap_unknown`, shown as "swap not priced:
  entries refused, exits still close"): a cost the engine cannot price is never taken as 0. `swap_triple_weekday` uses MT5 numbering (0 = Sunday). Read it with
  `sqlite3 /opt/goldbot/state/instruments.db 'select account_id, symbol, currency_profit, swap_long_per_lot, swap_short_per_lot, swap_note, updated_utc from instrument_terms'`.
- **Unreadable (`instruments_db_unreadable`).** A corrupt file, a newer schema or a full disk refuses entries on every
  non-gold book of the engines that read it; gold and every exit keep running (no exit reads this file). Fix: stop the
  multi-instrument engines (`goldbot-engine@icm-probe`, `goldbot-engine@vantage-demo`), then either delete the file and its journals
  (`sudo -u goldbot rm -f /opt/goldbot/state/instruments.db /opt/goldbot/state/instruments.db-wal /opt/goldbot/state/instruments.db-shm`;
  the engine rebuilds every row from `symbol_info` within one terms refresh) or restore it alone from the backup (0.6,
  "To restore one file only"), and start the engines again. Deleting is the usual choice: the rows are a cache of the
  terminal's terms.
- **Session cache (`instrument_sessions`, incident 2026-11-02).** Each non-gold book's broker session table, read at
  most once per 24 h and reused by a restart: an engine start makes no session read, and the books' reads run one at a
  time after its loop starts (each book keeps its static session profile until read). A failed read keeps the profile
  and is tried again after 30 min. It is a cache: deleting the file (above) costs one read per book. To force a fresh
  read of one book: `sudo -u goldbot sqlite3 /opt/goldbot/state/instruments.db "delete from instrument_sessions where symbol = '<broker symbol>'"`,
  then restart that account's engine.
- **`instrument_unverified`.** The instrument's terms are not confirmed on this terminal: its entry in
  `config/instruments.yaml` still has `verify: true` or `enabled: false` (the brokers' public contract specifications,
  not yet checked), the terminal quotes a different point or digits than the registry, or the terminal cannot describe
  the symbol (`symbol_info` failed). The engine still runs that book (bars accumulate, exits close, health reports it)
  but refuses every entry on it. The engine log names which (`<account>: instrument_unverified: <key> ...: entries
  refused, exits run`). It is not a fault; it clears only by the enable step below, never by editing the database.

### Enabling the instruments after a deploy (symbol check, then a small PR)

**Not in use since 2026-12-28: gold only (ADR 0125).** No account lists a non-gold instrument, so the symbol check
prints the account's gold alone and `symbols:<account>` is absent. Another instrument needs an amendment of ADR 0125
first. Never remove an account's `instrument_magic_index`: the exits of a position left in a former book depend on it.

The release ships every non-gold instrument with `enabled: false` / `verify: true`. After the deploy, on the brain:

1. Run the check for both multi-instrument accounts (read-only; it never places or changes anything):
   `python -m goldbot.ops.symbol_check icm-probe` and `python -m goldbot.ops.symbol_check vantage-demo`.
   Each prints the account's gold, then one line per instrument: `ok`, or its problems with the terminal's own terms in
   `config/instruments.yaml`'s field names (contract_size, digits, point, min_lot, lot_step, currency_profit,
   swap_rollover3days); `note:` lines (session-hour differences) are informational only.
2. Correct `config/instruments.yaml` from that output: every field a line reports as different takes the terminal's value.
   Never renumber a `magic_block`.
3. Only for an instrument whose line reads `ok` (after the correction, run the check again): set `verify: false` and
   `enabled: true`. Anything still failing (not listed, trading disabled, symbol_info failed) stays `enabled: false` /
   `verify: true`, with the reason in the follow-up PR.
4. Open a small follow-up PR with only that `config/instruments.yaml` change and the symbol-check output summarised
   (symbols and terms only, never an account login). After it merges and deploys, restart the two engines
   (`goldbot-engine@icm-probe`, `goldbot-engine@vantage-demo`); health `symbols:<account>` lists the enabled symbols
   and the dashboard's entry status drops `instrument_unverified` for them.

Before step 1 the boxes must be ready (previous section: Market Watch, max bars 100000, the icm-probe swapfile).

### Program ledger sync (Mac -> brain)

`python -m goldbot.ops.run ledger sync` sends the Mac's new ledger rows to the brain's `state/program.db` over ssh with its own key, which may run one
command only (`goldbot-ledger-ingest.sh`, which ignores what the client asks for and runs `ledger ingest`: append-only, secret-scanned, bad rows rejected,
prints `ack N`). Install (owner steps, once): on the Mac `ssh-keygen -t ed25519 -f ~/.ssh/goldbot_ledger -N ''`; on the brain install the script as root
(`install -m 755 -o root -g root goldbot/ops/linux/goldbot-ledger-ingest.sh /usr/local/libexec/goldbot/`, same pinned-SHA pattern as the chart scripts) and then
`echo 'restrict,command="/usr/local/libexec/goldbot/goldbot-ledger-ingest.sh" <pubkey>' | sudo -u goldbot tee -a /var/lib/goldbot/.ssh/authorized_keys`.
Run: `GOLDBOT_LEDGER_REMOTE=goldbot@<brain> GOLDBOT_LEDGER_KEY=~/.ssh/goldbot_ledger python -m goldbot.ops.run ledger sync` (the host stays in your shell, never in the repo).
A rejected or unacknowledged batch stays pending and is retried on the next run (exit 1). Backfill once with `ledger import all` (the registry is fetched
from release `research-v1` with `gh`). Remove: delete the key line from the brain's `authorized_keys`.

### Discovery nightly on the brain (ADR 0090)

Accepted (quant GO and SRE GO 2026-11-18, ADR 0090 Status); **enable not before 2026-11-22 22:00 UTC**, and never on
the same night as another new brain job (in particular `arm_lifecycle`): one change a night, so a slow engine or a
memory alarm has one suspect. `research.discovery.k_cap_quarter` is the research director's per-quarter K cap
(docs/research/discovery-k-cap-2026-11-18.md: 2026Q4 15000, 2027Q1 0); a quarter not listed, or 0, refuses every
night. 2027Q1 moves to 30000 only on the director's written Q4 read. To turn it on (Claude runs it; the owner does
nothing):
1. The 2010-2017 research 1m files are on the brain at `/opt/goldbot/data/_raw/bars` (per-year
   `xauusd_1m_dukascopy_<year>.parquet`; local only, never published). Add to the brain's
   `config/settings.local.yaml`:
   `research: {discovery: {enabled: true, bars_path: /opt/goldbot/data/_raw/bars, first_night_dry: true}}`.
   Only the explore years are ever opened. `first_night_dry: true` is the shipped default; write it anyway so the
   flip in step 5 is a visible one-line edit.
2. Try it first without writing anything: `python -m goldbot.research.autodisc.discovery --state-dir state --dry-run`
   (prints, per timeframe, whether it is reachable under the power rule, the priors, the catalogue triage, both
   budget lines and `max_rss_mb`, the run's peak RSS). Above ~2,000 MB stop and tell the sre.
3. Restart the scheduler service. The next 01:00 UTC run shows as `job:discovery_nightly` and `discovery_last_run`
   in `goldbot run health`; the job result carries `elapsed_s` and `max_rss_mb`, and its health line starts with
   `WARN` once a night uses more than 80 % of `budget_s` or its peak RSS passes 2,048 MB.
4. The deploy note records the first enabled night: the child's peak RSS (`max_rss_mb` in the job result), its runtime
   (`elapsed_s`), and the engine heartbeat lag while it runs (01:00 to 04:05 UTC at worst) (`python -m goldbot.ops.run health --json` at
   about 01:30 and 02:30: the largest `heartbeat:` and `engine_loop:<account>` age; compare with a night without the
   job). An engine loop that lags past its warn threshold while the child runs: roll back (below) and tell the sre.
5. The first enabled night is dry for the hand-off (quant condition (b)): it books its K (ledger and registry, as any
   night: an uncounted search would be a hidden trial) and writes its report and run record, but writes no
   `candidate_arms` row. The report `state/autodisc/discovery-<day>.md` has a "first night dry" section listing what it
   would have offered. The quant-reviewer reads it; only then set `first_night_dry: false` in settings.local.yaml and
   restart the scheduler. **Flip it once quant has reviewed the first night's report**: until then every night stays
   dry and still spends K (booked, nothing offered). A withheld survivor is not offered that night; a later night may
   find it again, and its K is already counted, so a re-offer adds no trial.

**Rollback**: `research.discovery.enabled: false` in settings.local.yaml and restart the scheduler (one flag; the
default is off). Nothing else needs undoing: the K already spent stays in the ledger and the registry.

Alerts: a failed or killed night FAILs `job:discovery_nightly`, which the health -> Telegram path tells the owner.
While enabled, `discovery_last_run` WARNs (and is told) when no night has succeeded (status `ok`, `budget` or
`over_budget` in aux.db `discovery_runs`) for 26 h. Disabled: no check, no alert. Memory: the child's bound is
RLIMIT_DATA `memory_mb` 4,096 MB plus oom_score_adj 500 (the kernel kills it before an engine); there is no per-child
cgroup MemoryMax (that would need `Delegate=yes` on the unit), so the 2,048 MB health warning is the early signal.

Each night: `state/autodisc/discovery-<day>.md` (power admitted/refused per timeframe, the survivors report), one row
in aux.db `discovery_runs`, and the offered survivors in `state/discovery_real.db` (`candidate_arms`). An offered
survivor becomes a demo arm only through `python -m goldbot.ops.run autodisc-register <spec_hash> --account <demo>
--prereg <path>#<section> --stage explore` (the forward reading rule written first).
If the job is killed at its budget, lower `research.discovery.population` or drop a timeframe; nothing is lost (the
night's K stays in the ledger and the next run counts it in the registry). Every night that does not finish (killed,
an error, out of memory) leaves a `killed` or `failed` row in aux.db `discovery_runs` with the reason. One run at a
time: a foreground run while the job runs (or the reverse) is refused by the lock `state/autodisc/discovery.lock`.
A survivor whose kill rule could not read it by its `until` (under 50 expected candidates or 10 signal days in 42
days) is not offered: the report counts it as "kill rule unreadable". The report also counts power-gate refusals
("not K").

### Autonomous discovery on the Mac (ADR 0058 phases 2-3)

The search reads the local-only 1m bars, so it runs on the owner's Mac, never on the brain (`research.autodisc.nightly_enabled`
stays false there). Install the nightly agent once (Claude may run it; the owner does nothing):
`scripts/install_autodisc_launchd.sh` prints the plist and commands (dry run); `scripts/install_autodisc_launchd.sh --apply` installs
`~/Library/LaunchAgents/com.goldbot.autodisc.plist`. At 01:30 local (or on wake, if asleep then) it runs
`scripts/autodisc_nightly_mac.sh`: `scripts/autodisc.py nightly --timeframe 15m`, then `1h`, then `4h`, one after another, each logged
to `~/tmp/autodisc/<day>-<tf>.log`, a one-line summary per run in `~/tmp/autodisc/nightly.log`, survivors reports in
`state/autodisc/`. Every real night tops up the registry's discovery K (`state/research_registry.discovery.jsonl`, never a trial).
Remove: `scripts/install_autodisc_launchd.sh --uninstall`. The agent runs whatever branch the Mac checkout has open at
01:30 (it does not switch or pull): keep that checkout on `main` (or the branch you mean to search with) overnight. Set
`research.autodisc.cost_table` (or pass `--cost-table`) to the measured `costs_measured.json`: a survivor judged on
priors-only costs cannot advance, and every confirm or holdout read refuses priors (A4 cost floor).

Confirm and holdout (design 3.3 / 3.5; each read happens once and is charged one trial slot from the quarter's open budget):
1. Merge the shared registry in first: `python -m goldbot.research.registry_sync fetch ~/tmp/registry-release.jsonl`, then
   `python -m goldbot.research.registry_sync merge state/research_registry.jsonl ~/tmp/registry-release.jsonl -o state/research_registry.jsonl`.
2. `python scripts/autodisc.py confirm-prereg <spec_hash>`: refused unless the spec is a recorded survivor with DSR >= 0.95 at the
   cumulative K_search on 200+ events; at most 8 a month, one monthly batch.
3. `python scripts/autodisc.py confirm-run --batch YYYY-MM`: reads the whole batch once on 2018-01 .. 2025-09 (Holm across it),
   writes the trial and verdict rows; refused when the budget has no open slot (2026Q4 has none unless the program-director extends it).
4. `python scripts/autodisc.py holdout <spec_hash>`: a confirm passer only, once; a failed holdout is final.
5. Save the registry (`python -m goldbot.research.registry_sync save state/research_registry.jsonl`).
A confirm or holdout passer may then become a demo arm with `python -m goldbot.ops.run autodisc-register` (default: passers only;
`--stage explore` registers an explore survivor as a demo-learning arm, journalled as such). Nothing here touches live.

### CPCV evidence (`cpcv_evidence`; M16, ADR 0083 amendment)

Health check `cpcv_evidence` (goldbot/ops/checks/cpcv.py) WARNs when a trial that passed the research gates has no
usable CPCV/PBO evidence for the current UTC quarter (missing, failed, another feature version, or no PBO although its
family has other walk-forward trials). Phase gate 1 (`backtest_to_paper`) has a `cpcv` item that reads the same evidence and never runs CPCV. The
`tournament` job promotes a shadow agent to live only with clean evidence:
it runs CPCV on demand when the evidence is missing and lists every agent it held back, with the reason, under
`cpcv_refused` in its result (`job:tournament`). A "CPCV veto" (PBO above 50% or most paths negative) is the gate
working: the trial stays in shadow, nothing to fix. To produce the evidence before the tournament, run
`scripts/research_pass.py --cpcv <trial#> <peer#> ...` (usage in its docstring) on the host where the tournament runs,
naming the trial and its family's other walk-forward trials on its timeframe: the evidence sidecar is local to the
host. "CPCV failed: no <tf> bars" means the store has no bars for that timeframe: load the history (section 2.5).

### Feedback loop (`feedback_loop`, `ci-loop` issue; R140)

Health check `feedback_loop` (goldbot/ops/checks/loop.py) FAILs when a writer the learning loop depends on is stale or
failing; the daily `loop_check` job (07:05 UTC) also comments on the open GitHub issue labelled `ci-loop` (one a day; no
token or a failed post: `state/aux/daily_review/outbox/<day>-ci-loop.md`). "can't check <writer>" is a WARN that is also
alerted: the state it reads is unreadable, which is never a pass. Per writer:
- `weights`: bandit weights older than 36 weekday hours, or none for a broker whose exploration trades closed. Read
  `job:nightly_costs` and `journalctl -u goldbot-scheduler | grep -i exploration`; the learner runs inside nightly_costs
  (Mon-Fri 23:10). After the fix the next slot runs it.
- `reviews`: `state/aux/daily_review/<day>.json` or Monday's `weekly-<sunday>.json` missing for its slot. Read
  `job:daily_review`; rerun one day with `python -m goldbot.ops.run daily-review --date <day>` as the goldbot user.
- `proposals`: a weekly roll-up with proposals nobody marked read within 8 days. The consumer is the research
  director, run from the Mac Claude session (the brain's `research_director` job is off without an Anthropic key;
  BACKLOG 216): `scripts/weekly_proposals.sh` lists the unread roll-ups (read-only, over ssh, as the goldbot user);
  for each, decide (queue a proposal for its own pre-registration, or decline with the reason), then
  `scripts/weekly_proposals.sh --mark weekly-<day>.json "<decision>"` records it in
  `state/aux/daily_review/consumed.json` (first record stands; any consumer name passes the check). The Saturday
  `weekly_review` job also marks the roll-ups of its window. Marking runs nothing.
- `registry`: the latest job's `registry_sync` failed, or rows waited more than 36 h in `state/registry_outbox/`. The
  brain token is read-only on purpose (decision 2026-11-01): publish from the Mac with `scripts/registry_publish.sh`
  (reads the outbox and the brain's whole `research_registry.jsonl` over ssh, uploads with the Mac's gh), which the
  launchd agent runs daily (see "Registry publish from the Mac" below); the brain's daily `registry_outbox` job (10:20
  UTC) reads the release and clears the outbox once it holds the outbox's rows (`last_result` `{"outbox": "cleared" |
  "waiting" | "cant_check" | "empty"}` in `state/scheduler.json`). A Mac asleep at 09:15 Mac local time publishes on
  wake, which can delay the clear by one day (to the next 10:20 run). A 403 on a GET
  means the token lost `Contents: Read-only` too: sre re-issues it and stores it on the brain with
  `python -m goldbot.ops.accounts set github-token`.
- `jobs`: a job's last run errored; the same text is in `job:<name>`.

### Learning jobs (`learning_jobs`, told on Telegram; plan 2026-12-11)

Health check `learning_jobs` (goldbot/ops/checks/loop.py, goldbot/ops/learning_contract.py) judges every learning job
(nightly_costs' learner, recalibrate, self_retrain) by what its last run produced, not by whether it finished. It is
its own check, not a line of `feedback_loop`, so a standing FAIL here never hides a later feedback_loop FAIL (health
alerts only on a change). WARN names the job, what was zero (`rows 0`, `weights 0`, `published 0`,
`not_started <broker>:<reason>`) and since when (the first run of the streak); FAIL on the third run in a row, on an
empty result (`{}`) of a job that must always return output, or when a job of a closed spec (rl-v1) is scheduled. Only
results recorded by a release with the contract (they carry `output_contract`) are judged: a result stored before it
is skipped until the job's next run. Read the job's `last_result.output_contract` in `state/scheduler.json`.
- `recalibrate: not_started no champion/challenger` is recalibrate returning `{}`: no model is champion or challenger,
  so there is nothing to recalibrate. Same root cause as `self_retrain: published 0` (0 served): fix self_retrain, not
  recalibrate.
- The known gap until G3 (2027-01-15): `self_retrain: published 0` with `not_started vantage:no labels`, rows and
  weights not zero (it trained, nothing was promoted to serve), and `recalibrate: not_started no champion/challenger`,
  `since` unchanged from the first week. self_retrain runs weekly (Sunday 15:00 UTC), so its FAIL lands on the third
  weekly WARN in a row, about 3 weeks after the first run under the contract; that FAIL is the same known gap, not a
  new failure. A NEW failure is anything else: `rows 0` or `weights 0` on self_retrain (no labels or features reached
  it), nightly_costs `rows 0` / `weights 0` on a trading day, `empty result`, a closed spec scheduled, or `since`
  moving (the job produced in between and stopped again).
- A nightly_costs run for a UTC day the gold market was closed (weekend or a CME metals holiday, early halts included:
  24 and 25 Dec) shows `market closed <day> (not counted)` and does not advance the streak, so a quiet Christmas does
  not FAIL the learner; the third WARN is the third trading day with nothing labelled.
- Deploy day of the contract: health shows a new `learning_jobs` check, `ok` ("no learning job has a run under the
  contract yet"); `feedback_loop` loses its learning_jobs line (it can only improve). The first `learning_jobs` WARN
  reaches Telegram after the first contract run that produced nothing (nightly_costs 23:10, recalibrate Saturday
  11:30, self_retrain Sunday 15:00 UTC). If a deploy ever reports `deployed_degraded` naming `learning_jobs`
  (goldbot-deploy.sh: a check worse than before the deploy), it is report only, the deploy stays: read the check. The
  next 07:05 `loop_check` comments on the `ci-loop` issue with the learning_jobs text, and the 07:15 `findings_check`
  announces row LEARNING-JOBS-PRODUCE on #34. Both are the same finding; nothing to do beyond the steps here.
- A zero output is not fixed by loosening a gate: name the first missing link (no labels, no features, gate refused
  everything) and route it to the ml-researcher (findings row LEARNING-JOBS-PRODUCE). A closed spec scheduled again:
  remove it from `goldbot.ops.jobs.JOBS` (its spec reopens only with a new card).
- geo-v1 is CLOSED (2026-12-12, history read 8ef570a0ee5e ABSTAIN; prereg section 5, `CLOSED_SPECS["geo-v1"]`):
  `geo_label`, `geo_finetune` and `geo_refit` are not scheduled, no account has `geo_policy` and the GEO rows are
  retired. The geo-v1 bullets below describe the jobs while they ran and apply only if a new card reopens them. A
  `learning_jobs` FAIL naming a geo job means it was scheduled again: remove it from `goldbot.ops.jobs.JOBS`. Keep
  `state/geo/` and the aux geo tables (audit; backed up with state/).
- geo-v1 gates (`LearningJob.gated`, SRE review 2026-12-11 HIGH 1): `geo_finetune` / `geo_refit` read `ok` with
  `gated until <day>` while their only not_started reasons are the card's waits: `k_not_booked` until 2026-12-21,
  `no_champion` (fine-tune) and the history read's two waits `history_not_passed:no_completion_row` /
  `history_not_passed:not_booked_in_ledger` (refit) until G3, 2027-01-15 (any other `history_not_passed:<why>`, an
  unreadable ledger, another spec_sha or a FAIL verdict, is a fault or a result and WARNs at once; reasons are matched
  by exact name), and `shadow_pointer` (both;
  a SHADOW waiting for its one look, card section 10a) until 2027-02-15. The day after a deadline the
  same result WARNs, then FAILs on the third: the card's date was missed, report it to the research director (no
  gate is moved by hand). `bootstrap_null` (two shadows failed under this K) is not a gate: it WARNs, and the
  procedure's result is "bootstrap NULL (underpowered)"; report it, never write a third shadow by hand.
  `killed` (the kill latch in `geo_suspended`; card section 8) is terminal: the spec is closed, the refit, the
  fine-tune and any shadow refuse, and both jobs read WARN with "terminal" on every run and never FAIL (a deliberate end
  state, not a stall). Report the closure to the research director; never clear the latch by hand.
  `suspension_unread` (the latch table cannot be read) is a fault: WARN, then FAIL on the third run; fix the aux.db.
  `weekly_only:<freeze day>` (two reverts in 7 days froze the fine-tune to the weekly refit) is gated ok for 7 days
  after the freeze; past that the weekly refit has not promoted a model, and it WARNs and FAILs as normal.
- geo-v1 shadow stall (SRE re-verify S6 C2): `geo_label` reports `shadow:no_decisions` when the SHADOW is 3+ session
  days old and none of its decisions fell in the last session day. It is not a gate: WARN, then FAIL on the third
  night. Check that the GEO rows are wired and entering on icm-probe (engine log `geo-v1 serving not wired`,
  `exploration_refused` for the `<ARM>GEO` rows) before anything else; the look cannot come without decisions.
- geo-v1 rate tripwire: RETIRED as a hold (quant S7 ruling, card section 10a). The kill and revert reads take at most
  16 model rows a session day (the lowest sha256 of the candidate id), so a high candidate rate no longer needs a
  rerun or a release. `geo_label` still reports `geo_rate` (mean GEO decisions per session day over the first 20
  session days); nothing writes aux 60 `geo_holds`, and there is no owner or operator step. A `geo_off:rate_hold`
  refusal in the engine log now means a hold row from an older release or an unreadable `geo_holds` (fail closed):
  check `sqlite3 state/aux.db "SELECT * FROM geo_holds"` and report it to the research director.
- geo-v1 label attrition (quant S7 ruling, LOW): `geo_label` reports `labels.attrition` (decisions, aged out and no
  path per arm) and WARNs `geo:label_attrition` when aged out plus no path exceed 5 % of the decisions. Check the
  account's 1m minutes (`label_bars:<account>` errors, gaps in the entry minutes) before anything else.
- geo-v1 history rows, the build (`scripts/research/geo_history_rows.py`). It runs on the Mac, which holds the
  pinned sr-v4 rows `~/tmp/hr-rows-1130` and the Dukascopy `raw/`; the brain holds neither. The rows are built
  before K is booked, because the K row's config carries their provenance (card section 1). This build is the one
  accepted Mac step of the geo-v1 loop (every other job runs on the brain or the ops VM): market data stays
  local-only (never published, never on the brain), so the rows are built where `raw/` is and only the rows travel.
  1. Dry run: `python scripts/research/geo_history_rows.py --bars <repo>/raw`. It prints counts per year and arm,
     the tier drop per year, the market tuple and the card's floors, and writes nothing.
  2. Build: add `--out ~/tmp/geo-history/history.parquet`. It prints the sha256 and writes the manifest
     `<out>.json` beside the file.
  3. Copy both files to the brain and hand them to the goldbot user, in one line from the Mac. The copy lands in a
     fresh `mktemp -d` directory (mode 0700) under the admin user's home, never a shared /tmp (SRE re-verify S7 N2),
     is written as the goldbot user (root never touches a service path) and the directory removed; it prints the installed sha256:
     `d=$(ssh -o BatchMode=yes -F ~/.ssh/goldbot.conf goldbot-brain 'umask 077; mktemp -d "$HOME/geo-rows.XXXXXX"') && scp -o BatchMode=yes -F ~/.ssh/goldbot.conf ~/tmp/geo-history/history.parquet ~/tmp/geo-history/history.parquet.json "goldbot-brain:$d/" && ssh -o BatchMode=yes -F ~/.ssh/goldbot.conf goldbot-brain "chmod 0700 $d && sudo -u goldbot mkdir -p /opt/goldbot/state/geo && for f in history.parquet history.parquet.json; do cat $d/\$f | sudo -u goldbot tee /opt/goldbot/state/geo/staged-\$f >/dev/null || exit 1; sudo -u goldbot chmod 0640 /opt/goldbot/state/geo/staged-\$f || exit 1; done; rm -rf $d && sudo -u goldbot sha256sum /opt/goldbot/state/geo/staged-history.parquet"`.
     Check the sha256 it prints against step 2.
  4. The evaluator books K. The K row's config carries spec, spec_sha and loop_sha, plus the manifest's
     `sha256` as `rows_sha256`, `entry_rule`, `tiers_sha256` and `market_sha256`.
  5. On the brain, run the runner's dry run as the goldbot user:
     `sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python scripts/research/geo_v1_train.py --rows state/geo/staged-history.parquet'`.
     It refuses unless the K row carries all four values and they match the rows. The evaluator adds `--apply`
     once.
  The same inputs give the same bytes under the same pyarrow version (the manifest records it; the Parquet
  footer names it), so a rebuild in the same environment gives the same sha.
- geo-v1 history rows (SRE review 2026-12-11 MEDIUM 3): `scripts/research/geo_v1_train.py --apply` copies `--rows` to
  `state/geo/history-<sha256>.parquet` (backed up with state/) and books that absolute path and the sha. After a
  restore or on a new brain, check the copy is there (`ls state/geo/`) before the 23:50 fine-tune: `geo_finetune` /
  `geo_refit` with `not_started history_rows:missing` means neither the booked path nor the sha-named copy holds the
  booked bytes. Restore `state/geo/` from the backup (`goldbot.ops.backup`); never re-run the read (it is read-once)
  and never copy other rows under that name (the sha is re-checked, so a wrong file is refused, not read).

### Findings register (`findings`, issue #34; R175)

Every audit finding and owner directive is a row of `config/findings.yaml` (owner role, severity, due date, source,
and a check: goldbot/ops/finding_checks.py lists them). The daily `findings_check` job (07:15 UTC) re-measures every
row on the brain's data, stores the result in aux.db `findings_history`, and comments once a day on #34 with each row
that is new, regressed, closed or past due (an overdue row again every `findings.remind_days`, 7); critical/high
events also send one Telegram line. Status: `closed` (check passes), `open` (fails, not due), `unknown` (check cannot
read its data, not due), `overdue` (past due and not closed; "can't check" past due is overdue: no evidence is not a
fix). Health `findings` WARNs while a critical/high row is overdue (shown once the job has run; not told on Telegram:
the job already announces it).
- Read the table: `python -m goldbot.ops.run findings --stored` as the goldbot user (the last run), or without
  `--stored` to evaluate now (read-only: nothing stored or posted; `--no-github` skips the GitHub reads).
- Close a row by fixing what its check measures; the next run says `closed`. A `manual` row closes only by setting
  `done_on` and `evidence` (a commit, PR or document) in a PR. Never delete an open row: move its due date or change
  its check in a reviewed PR, with the reason in `source`.
- Add a row for every new finding or directive in the same PR that reports it (the owner is the role accountable for
  the fix). The file is public: no login, host, email, account number or money figure; the loader refuses them.
- `job:findings_check` failing: the register does not load (an unknown check, a bad parameter, a duplicate id, an
  unknown owner or a refused line; the error names it). Fix the file on main and the next slot runs.
- No comment on #34 although events exist: no `github-token` on the brain or the post failed; the events stay pending
  (`posted` 0) and go out with the next day's comment. A critical/high event still sends its Telegram line that day
  ("not posted on issue #34"), once: look at the token first. `CYCLE-STOPPED` is then judged on the last scorecard date
  the brain read, so it fails 3 to 4 days after that date even while the cycle runs; a new token clears it.
- A `private: true` row (an open security weakness) has a generic title and its measurement is never posted; read it
  with the CLI on the brain and the private audit notes. Never write the weakness itself into the register.
- A `github_security` row reads "can't check" on the brain: GitHub shows `security_and_analysis` only to an admin token. Verify
  in the repository settings; if no admin read is possible, change the row's check to `manual` with the date and the
  evidence in a reviewed PR (it would otherwise turn overdue on its due date).

### Store compaction (`compaction`; BACKLOG 242)

Health check `compaction` (goldbot/ops/checks/compaction.py) appears once `journal_compact` has finished a run (or a
spill directory exists) and WARNs on either:
- a table deferred on 3 runs in a row (`deferred_streak` in `job:journal_compact`'s result): the 30 min time box
  (`compact.time_box_s`) does not drain the backlog. Read the result per table (`partitions`, `deferred`,
  `duration_s`). One heavy table (a new one in `compact.tables`): let it drain over a weekend, or raise `time_box_s`
  in `config/settings.local.yaml` within the 03:40-05:00 quiet window (engines keep the disk; `pause_s` stays). A
  deferral that grows every night means compaction cannot keep up with the writers: data-engineer reviews the table.
- `<data_root>/.compact_tmp` left unchanged for more than 6 h with no `journal_compact` run in flight: a killed run's
  DuckDB spill files. Check no run is in flight (`job:journal_compact` finished after it started), then remove it as
  the goldbot user: `sudo -u goldbot rm -rf <data_root>/.compact_tmp` (the next run recreates it; no partition data
  lives there). Then find why the run died (`journalctl -u goldbot-scheduler`, OOM in `dmesg`).
A "can't check" WARN means the scheduler status is unreadable: see the scheduler checks first.

### Registry publish from the Mac (launchd; BACKLOG 215)

The brain's `github-token` cannot write release `research-v1` (decision 2026-11-01), so the Mac publishes the brain's
`state/registry_outbox/` and its whole `state/research_registry.jsonl` (rows written after the outbox snapshot,
incident 2026-11-18) daily with `scripts/registry_publish.sh`, run by the user agent `com.goldbot.registry-publish`
(template `goldbot/ops/macos/com.goldbot.registry-publish.plist.template`; runner `scripts/registry_publish_mac.sh`).
- Install, once, from the main checkout (not a worktree; the agent runs that checkout's scripts):
  `scripts/install_registry_publish_launchd.sh` (dry run: prints the plist), then the same with `--apply`. It runs
  at 09:15 local and, after a slot missed while the Mac slept, on wake. Run once at once with
  `launchctl kickstart gui/$(id -u)/com.goldbot.registry-publish`.
- Each run appends one line to `~/tmp/registry-publish/publish.log` (`<utc> ok|FAIL rc=<n> <last line>`); the full
  output is in `run-<utc>.log` next to it (30 kept). Status: `launchctl print gui/$(id -u)/com.goldbot.registry-publish`
  (`last exit code`).
- Needs, under launchd: ssh to `goldbot-brain` with a key that needs no prompt (`~/.ssh/goldbot.conf`; a passphrase
  key must be in the keychain, `UseKeychain yes`), `gh` logged in with write access, the checkout's `.venv` or `uv`.
  PATH is set in the plist (Homebrew, `~/.local/bin`).
- Detection when it does not run (Mac off, agent unloaded, ssh or gh failing): the brain's `feedback_loop` FAILs
  `registry` once rows wait more than 36 h; recovery is the same script by hand, then read the FAIL line in
  `publish.log` for the cause.
- Remove: `scripts/install_registry_publish_launchd.sh --uninstall`.

### Long daily history (1d/1w warm-up, BACKLOG 251)
A live 1d/1w arm warms up from `<data_root>/<engine.long_history_dir>/bars/xauusd_1d.parquet` (default
`raw/engine_daily/bars/`, engine-only: the research file `raw/daily/bars/` is never written by the brain). The settings
refuse 1d/1w, so nothing reads the file and the brain has none.

**Retired 2026-12-31:** the nightly job `long_history_refresh`. After 48 runs, none of them failed, it still did nothing
(`no_file`: the file is copied by hand for a 1d/1w go-live, which never came). `goldbot.config.GO_LIVE_BLOCKERS_1D_1W`
now names it, so 1d/1w cannot be switched on without it.

**Bring it back, as part of a 1d/1w go-live (BACKLOG 253):**
1. Revert the commit `fix: retire the long-history refresh job` (the `JOBS` entry, the settings slot, the blocker), take the job out of
   `config.RETIRED_KEYS`, and in
   the same change make `refresh_job` raise on `no_file`, `stale` and `no_gold_account`, so the job FAILs instead of reading OK.
2. Copy the research file `raw/daily/bars/xauusd_1d.parquet` from the Mac to `raw/engine_daily/bars/xauusd_1d.parquet` under
   the brain's data root. A file whose last row is more than 120 days old is `stale`: copy a current one, it is never rebuilt.
3. The job appends the engine store's complete days (rows marked `source = engine_1m:<broker>`), never a day dated inside
   the sealed holdout. `no_minutes`: the store has no minutes after the file, check the engine's history. `holes`:
   weekdays without minutes.

Once 1d/1w are live, `long_history:<account>` warns (Telegram) when an arm has been held back (`history_gap`) more than a
day, and the preflight item `long_history` fails when the history does not reach the engine window.

### Demo accounts without limits (ADR 0097)

`demo_unlimited: true` in config/accounts.yaml lifts every account-configured cap on a demo probe_only account. Every
account ships with it **false**. Turn it on for icm-probe only at its canary (one line, then the normal deploy). Turn it
on for the other demo accounts only after a clean 24 h canary and the W2-4 dispatch. To turn it off, set it to false
and deploy. On the first read after that, the drawdown stage jumps to whatever the drawdown says, which may be HALTED;
the owner's /rearm clears that as usual.
Setting the flag on an account that is already HALTED changes nothing until the owner re-arms: it keeps every cap
and `drawdown_halt` shows (trading-safety L1).

The canary is clean when all of these hold over 24 h with the market open:
- `exit_latency:icm-probe` is ok;
- `demo_floor:icm-probe` is ok;
- no orphan positions (no `adopt_orphan` journal rows);
- every open position has its broker stop;
- `entry_yield` journal rows are present but no signal went stale because of them (`exploration_stale` count not up
  against the week before).

### Exit latency (`exit_latency:<account>`)

What it measures: the engine publishes the p99 of the gaps between loop passes while a position is open
(`exit_wait_p99_s` in engine_<account>.json). That gap is the longest a software exit waited (time barrier, weekend
cut, trail close, kill switch); broker stops fire regardless. The check FAILs above 5 s on an unlimited account and
WARNs on any other.

What to do:
1. In the deferral warning in the engine log ("pass budget ... phases"), read which phase is slow.
2. If the cause is entries, `entry_duty` in the engine state will be near 0.5. Set `demo_unlimited: false` on that
   account until the W2-4 dispatch lands.
3. If the cause is the bridge, follow "Bridge contention on an MT5 box".
4. Never raise `gate.CAPACITY_CEILING` (300 open positions) without a new measurement recorded in ADR 0097.

### Demo floor (`demo_floor:<account>`)

On an unlimited account:
- WARN: equity has fallen below half the closed-balance mark.
- FAIL: equity is below the floor (`risk.demo_floor.min_equity_frac`, 20 %). From that point every entry is refused
  `demo_equity_floor` and learning has stopped. Exits keep running.

What to do:
1. Check that the mark is right. A demo reset or top-up should show as a `capital_flow` journal row and move the mark.
2. If the reset was not reconciled (a `capital flow not applied` warning in the log), the mark is still the old one.
   No automated path resets it on an unlimited account, because its stage never moves:
   a. set `demo_unlimited: false` and deploy; the next read shows HALTED;
   b. the owner re-arms on the dashboard (TOTP, the usual re-arm conditions), which sets the mark to equity;
   c. set the flag back to true.
3. A genuine loss to the floor is a finding for the performance-analyst before anyone resets.
4. `risk.demo_floor.enabled: false` switches the floor off. After that, the broker's own margin call and stop-out are
   the only guards left; that decision is the owner's.
