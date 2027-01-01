#!/usr/bin/env bash
# goldbot "brain" on an Oracle Cloud Always Free Ampere A1 VM (Ubuntu 22.04/24.04, ARM): engine, supervisor,
# scheduler (retrain, research jobs), dashboard API, Telegram and news services under systemd. The MT5 terminal runs
# on the second VM (mt5_bootstrap.sh) and is reached through the bridge (goldbot/execution/bridge.py).
#
#   sudo bash brain_bootstrap.sh <40-hex commit id>   # the commit the owner checked is on GitHub's main (recommended;
#                                                     # docs/deploy/first-deploy.md: download it and check its sha256)
#   sudo bash brain_bootstrap.sh                      # whatever main is at this moment
#
# Credentials are NEVER in this script. Afterwards the owner stores them with `goldbot accounts ...` (docs/RUNBOOK.md,
# section "Free hosting on Oracle Cloud"). Services are installed but not started.
set -euo pipefail
REPO=https://github.com/engraamirkhan/goldbot.git
ROOT=/opt/goldbot
NODE_MAJOR=22                       # match CI (.github/workflows/ci.yml NODE_VERSION)
REF=${1:-}
LOG=/root/goldbot-bootstrap.log
if [ -n "$REF" ] && ! [[ "$REF" =~ ^[0-9a-f]{40}$ ]]; then
  echo "usage: sudo bash brain_bootstrap.sh [<40-hex commit id on main>]"; exit 2
fi
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
# A dropped SSH session must not stop the install half-way (docs/AGENT_STANDARDS.md "Root-run tooling"): SIGHUP and
# SIGPIPE are ignored from here on (children inherit it), and everything is also written to a root-only log. When the
# terminal is gone, tee keeps writing the log and `cat` drains the pipe, so no write fails.
trap '' PIPE HUP
exec > >(tee -a "$LOG" --output-error=warn 2>/dev/null; cat > /dev/null) 2>&1
echo "== goldbot brain bootstrap $(date -u +%FT%TZ) ref=${REF:-main}"

# Swap in compressed RAM (zram), never on disk: process memory holds tokens (security review of 70de628d). On the A1
# (12 GB) it is the OOM buffer (SRE audit 2026-11-20: no swap while the nightly jobs peaked at 5.4 GB next to the
# engines; set up on the live brain the same day). At most 4 GB, and never more than RAM (the fallback 1 GB micro of
# docs/deploy/first-deploy.md gets 1 GB: its builds are slower or need the stage build elsewhere). Swappiness 10: swap
# only under pressure, never paging out idle engine memory.
apt-get update -y -q && DEBIAN_FRONTEND=noninteractive apt-get install -y -q systemd-zram-generator
printf '[zram0]\nzram-size = min(ram, 4096)\ncompression-algorithm = zstd\nswap-priority = 100\n' \
  > /etc/systemd/zram-generator.conf
systemctl daemon-reload
# A buffer must not stop a rebuild (drill 2026-12-27: a kernel without the zram module ended the script here, 7 s in).
# Some Oracle kernels ship the module only in linux-modules-extra. The generator makes /dev/zram0 and dev-zram0.swap at a
# daemon-reload, and only when the module is there, so reload again after installing it. dev-zram0.swap is
# started explicitly so that the swap is on before it is read. `swapon` then decides, not the units: whatever is wrong is a warning here
# and again as the last lines. Never a disk swapfile instead (security review above).
if ! modinfo zram >/dev/null 2>&1; then
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q "linux-modules-extra-$(uname -r)" || true
  modprobe zram || true
  systemctl daemon-reload
fi
systemctl start systemd-zram-setup@zram0.service && systemctl start dev-zram0.swap || true
SWAP_WARNING=
swaps=$(swapon --show=NAME --noheadings || true)
if ! grep -q '^/dev/zram' <<< "$swaps"; then
  SWAP_WARNING="WARNING: no zram swap on kernel $(uname -r): fix it before the nightly jobs run (RUNBOOK 0.6 'Rebuild drill')"$'\n'
fi
other=$(grep -v '^/dev/zram' <<< "$swaps" | tr '\n' ' ' || true)
if [ -n "${other// /}" ]; then
  SWAP_WARNING+="WARNING: swap outside zram ($other): process memory holds tokens; swapoff it and take it out of /etc/fstab"$'\n'
fi
printf '%s' "$SWAP_WARNING"
echo "vm.swappiness = 10" > /etc/sysctl.d/99-goldbot-swap.conf
sysctl -q -p /etc/sysctl.d/99-goldbot-swap.conf || true

# A watchdog SIGABRT (goldbot-engine@ WatchdogSec) must not leave process memory, which holds tokens and the
# file-store secrets, in a core file or a crash report. A pipe core_pattern (apport, systemd-coredump) ignores
# LimitCORE=0, so apport is turned off and no process dumps core (persisted in sysctl.d; 60- sorts after
# systemd-coredump's 50-coredump.conf). docs/deploy/first-deploy.md checks /proc/sys/kernel/core_pattern.
echo "core_pattern was: $(head -c 200 /proc/sys/kernel/core_pattern 2>/dev/null || echo unreadable)"
systemctl disable --now apport.service 2>/dev/null || true
if [ -f /etc/default/apport ]; then sed -i 's/^enabled=1/enabled=0/' /etc/default/apport; fi
printf '%s\n' '# goldbot: no core files or crash reports (they would hold secrets)' 'kernel.core_pattern=|/bin/false' \
  > /etc/sysctl.d/60-goldbot-no-core.conf
sysctl -q -p /etc/sysctl.d/60-goldbot-no-core.conf || echo "WARNING: kernel.core_pattern not applied now (applies at boot)"

apt-get update -y
# restic: encrypted off-host backups of the state (goldbot/ops/backup.py, run by the scheduler as user goldbot)
DEBIAN_FRONTEND=noninteractive apt-get install -y git curl ca-certificates chrony build-essential xz-utils restic
systemctl enable --now chrony

# What root installs (systemd units, the root-run deploy script) comes from root's OWN shallow clone in a root-only
# directory, never from $ROOT: the service user can write that tree and its .git, and it runs code (pip/npm/Wine
# installs) before the installs below. docs/AGENT_STANDARDS.md "Root-run tooling".
OPS_SRC=$(mktemp -d /root/goldbot-ops.XXXXXX)
trap 'rm -rf -- "$OPS_SRC"' EXIT
if [ -n "$REF" ]; then             # exactly the commit the owner checked off-box (git verifies the content by its id)
  git init -q "$OPS_SRC/src" && git -C "$OPS_SRC/src" fetch -q --depth 1 "$REPO" "$REF" \
    && git -C "$OPS_SRC/src" checkout -q --detach FETCH_HEAD
  [ "$(git -C "$OPS_SRC/src" rev-parse HEAD)" = "$REF" ] || { echo "fetched commit is not $REF"; exit 1; }
else
  git clone -q --depth 1 "$REPO" "$OPS_SRC/src"
fi
OPS=$OPS_SRC/src/goldbot/ops/linux

id goldbot >/dev/null 2>&1 || useradd --system --create-home --home-dir /var/lib/goldbot --shell /usr/sbin/nologin goldbot
# The service user's tree is created by root once and then written only as goldbot: on a re-run, root must not
# follow a symlink goldbot planted there (chmod/chown as root would change the target).
if [ ! -d "$ROOT/.git" ]; then
  install -d -m 755 -o goldbot -g goldbot "$ROOT"   # root-ok: creates /opt/goldbot in root-owned /opt, empty so far
  sudo -u goldbot -H git clone -q "$REPO" "$ROOT"
  [ -z "$REF" ] || sudo -u goldbot -H git -C "$ROOT" checkout -q --detach "$REF"   # same code as root's copy above
elif [ -n "$REF" ]; then          # a re-run never moves an installed tree; say so when it is on another commit
  head=$(sudo -u goldbot -H git -C "$ROOT" rev-parse HEAD 2>/dev/null | tr -cd '0-9a-f' | head -c 40)
  [ "$head" = "$REF" ] || echo "WARNING: $ROOT is at $head, not $REF: left as it is (update it with sudo goldbot-deploy $REF)"
fi
sudo -u goldbot mkdir -p "$ROOT/state" "$ROOT/logs" "$ROOT/models" "$ROOT/data" "$ROOT/raw"   # raw/: broker_m1_copy
sudo -u goldbot chmod 700 "$ROOT/state"   # the secrets file (no desktop keyring on a server) lives here, owner-only

# Python 3.11 via uv (same minor version as CI)
sudo -u goldbot -H bash -c "curl -LsSf https://astral.sh/uv/install.sh | sh"
UV=/var/lib/goldbot/.local/bin/uv
sudo -u goldbot -H bash -c "cd $ROOT && $UV sync --frozen --extra live --python 3.11"   # exact versions from uv.lock

# Node 22 for the dashboard build (official tarball, checked against the published SHA-256)
if ! node --version 2>/dev/null | grep -q "^v$NODE_MAJOR\."; then
  ARCH=$(uname -m); case "$ARCH" in aarch64) NARCH=arm64;; x86_64) NARCH=x64;; *) echo "unsupported $ARCH"; exit 1;; esac
  VER=$(curl -fsSL https://nodejs.org/dist/index.json | python3 -c "import json,sys; print(next(r['version'] for r in json.load(sys.stdin) if r['version'].startswith('v$NODE_MAJOR.')))")
  TGZ="node-$VER-linux-$NARCH.tar.xz"
  curl -fsSLo "$OPS_SRC/$TGZ" "https://nodejs.org/dist/$VER/$TGZ"           # root-only directory, not /tmp
  curl -fsSL "https://nodejs.org/dist/$VER/SHASUMS256.txt" | grep " $TGZ\$" | (cd "$OPS_SRC" && sha256sum -c -)
  tar -xJf "$OPS_SRC/$TGZ" -C /usr/local --strip-components=1
fi
sudo -u goldbot -H bash -c "cd $ROOT/web && npm ci && npm run build"

# `goldbot <module> <args>` runs a goldbot CLI as the service user with the file secret store
cat > /usr/local/bin/goldbot <<'WRAP'
#!/usr/bin/env bash
# e.g. goldbot accounts bridge-use icm-demo   |   goldbot run health
set -euo pipefail
mod=$1; shift
cd /opt/goldbot && exec sudo -u goldbot -H env PYTHON_KEYRING_BACKEND=keyring.backends.fail.Keyring GOLDBOT_ALLOW_PLAINTEXT=1 \
  /opt/goldbot/.venv/bin/python -m "goldbot.ops.$mod" "$@"
WRAP
chmod 755 /usr/local/bin/goldbot

# bridge-tunnel@ (one per further account box) is installed, never enabled here: RUNBOOK 0.3b "Adding an account box";
# run-job@ (a oneshot, one scheduled job now) is started by hand only: RUNBOOK "Re-running a scheduled job"
for u in supervisor engine@ api scheduler telegram news bridge-tunnel bridge-tunnel@ run-job@; do install -m 644 "$OPS/systemd/goldbot-$u.service" /etc/systemd/system/; done
# The dashboard's public tunnel: installed here, started only once the owner account exists (RUNBOOK 2.7)
install -m 644 "$OPS/systemd/goldbot-dashboard-tunnel.service" /etc/systemd/system/
# The weekly Dukascopy pull (ADR 0118); a rebuilt brain had none (drill 2026-12-27)
install -m 644 "$OPS/systemd/goldbot-dukascopy-pull.service" "$OPS/systemd/goldbot-dukascopy-pull.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now goldbot-dukascopy-pull.timer   # writes bar files only; first run next Saturday 04:20 UTC
# Rollback floor (review MEDIUM-1): a release older than the engine watchdog never sends READY=1, so under
# Type=notify it trades for up to TimeoutStartSec (15 min) and is then stopped, over and over. Seeded once with the
# commit root installed these units from (root's own clone); a floor already there (the owner's) is left as it is.
# RUNBOOK 0.5 "Rollback floor".
install -d -m 755 -o root -g root /etc/goldbot
if ! { [ -e /etc/goldbot/rollback-floor ] || [ -L /etc/goldbot/rollback-floor ]; }; then
  floor=${REF:-$(git -C "$OPS_SRC/src" rev-parse HEAD)}
  if [[ "$floor" =~ ^[0-9a-f]{40}$ ]]; then
    printf '%s\n' "$floor" > "$OPS_SRC/rollback-floor"
    install -m 644 -o root -g root "$OPS_SRC/rollback-floor" /etc/goldbot/rollback-floor
    echo "rollback floor set to $floor"
  else
    echo "WARNING: no rollback floor written (commit id unreadable)"
  fi
fi
for s in goldbot-supervisor goldbot-engine@icm-demo goldbot-api goldbot-scheduler goldbot-telegram goldbot-news; do
  systemctl enable "$s"
done

# SSH key the bridge tunnel uses (its public half is authorised on the MT5 box for port forwarding only)
sudo -u goldbot -H bash -c "mkdir -p ~/.ssh && chmod 700 ~/.ssh && [ -f ~/.ssh/id_ed25519 ] || ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/id_ed25519"
mkdir -p /etc/goldbot
cat > /usr/local/bin/goldbot-tunnel <<'WRAP'
#!/usr/bin/env bash
# sudo goldbot-tunnel <mt5 private ip>   -> starts the SSH tunnel to the MT5 bridge
set -euo pipefail
echo "MT5_HOST=${1:?mt5 private ip}" > /etc/goldbot/bridge.env
systemctl enable goldbot-bridge-tunnel && systemctl restart goldbot-bridge-tunnel   # also moves a running tunnel
WRAP
chmod 755 /usr/local/bin/goldbot-tunnel
echo "bridge tunnel key (authorise it on the MT5 box with: sudo goldbot-mt5-authorize '<this line>'):"
sudo -u goldbot cat /var/lib/goldbot/.ssh/id_ed25519.pub

# Deploys: only versions the owner approves (Telegram [Deploy] or `sudo goldbot-deploy latest`), never by itself.
# The script runs as root, so a root-owned copy is installed from root's own clone ($OPS); the repo copy (writable by
# the service user) is never run or installed as root. To update it later: RUNBOOK 0.5 "Installing a new
# goldbot-deploy" (root downloads it from GitHub at the commit; the owner checks its sha256 off-box first).
mkdir -p /etc/goldbot
echo brain > /etc/goldbot/role
install -m 755 -o root -g root "$OPS/goldbot-deploy.sh" /usr/local/sbin/goldbot-deploy
# needrestart (run by unattended-upgrades) never restarts a goldbot unit (incident 2026-10-22; library updates land at the attended restart or reboot)
install -d -m 755 -o root -g root /etc/needrestart/conf.d
install -m 644 -o root -g root "$OPS/needrestart/goldbot.conf" /etc/needrestart/conf.d/goldbot.conf
install -m 644 "$OPS/systemd/goldbot-deploy.service" "$OPS/systemd/goldbot-deploy.timer" /etc/systemd/system/
systemctl daemon-reload
# --now: `enable` alone starts a timer only at the next boot (incident 2026-11-02: the brain's timer was enabled
# but never started, so no Telegram-approved deploy was ever applied). Safe here: it only applies an approval.
systemctl enable --now goldbot-deploy.timer

# Cloudflare Tunnel client for the dashboard (goldbot-dashboard-tunnel.service, RUNBOOK 2.7). Pinned
# version and SHA-256 (GitHub release asset digests); downloaded into the root-only directory and checked before dpkg.
CLOUDFLARED_VERSION=2026.10.0
if ! command -v cloudflared >/dev/null; then
  ARCH=$(dpkg --print-architecture)
  case "$ARCH" in
    arm64) CF_SHA=7e0d76de3858b6396bd234ae26182bee222133398667d2647b90381d00c00e98 ;;
    amd64) CF_SHA=9721287c28f78cb623e77c7b95a63feea87e909054d75666a0ec9eff20e5d548 ;;
    *) echo "unsupported $ARCH for cloudflared"; exit 1 ;;
  esac
  curl -fsSLo "$OPS_SRC/cloudflared.deb" \
    "https://github.com/cloudflare/cloudflared/releases/download/$CLOUDFLARED_VERSION/cloudflared-linux-$ARCH.deb"
  echo "$CF_SHA  $OPS_SRC/cloudflared.deb" | sha256sum -c -
  dpkg -i "$OPS_SRC/cloudflared.deb"
fi
echo "brain installed. Next: docs/RUNBOOK.md 'Free hosting on Oracle Cloud' (store secrets, then start services)."
printf '%s' "$SWAP_WARNING"
