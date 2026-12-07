#!/bin/sh
# mt5_box_backup.sh [--force] [--measure] <box-alias>...: back up each MT5 box's Wine prefix (Windows Python, the
# MetaTrader 5 terminals, their server lists and settings) and its root-owned goldbot scripts and systemd units to the
# encrypted, off-host restic repository, through the brain (goldbot/ops/box_backup.py; RUNBOOK "Bridge host
# reclaimed"). Run on the operator machine (the Mac or the ops VM) that has the ssh aliases in ~/.ssh/goldbot.conf.
#
#   scripts/mt5_box_backup.sh --measure goldbot-mt5-probe2    # read-only: the size the backup would send (du)
#   scripts/mt5_box_backup.sh goldbot-mt5-probe2 goldbot-mt5-icm2 goldbot-mt5-vantage
#
# Never credentials: the stream leaves out the terminals' saved logins (accounts.dat), keyrings, ssh and VNC files,
# and never reads /opt/goldbot (its state/.secrets.json holds the bridge token, login and password). Each part is
# streamed UNCOMPRESSED (restic deduplicates unchanged files between runs; security M1 2026-12-07) to a private
# temporary file here, checked whole (`tar -tf`), for any credential name and, for the Wine part, for a Windows
# Credential Manager store in its registry, and only then sent to the brain with its byte count and SHA-256; the brain
# re-checks both before its append-only restic key stores it (a truncated or unsafe stream never becomes a snapshot).
# The snapshots still name the broker accounts (terminal settings): private repository only, never dumped publicly.
# Held Mon-Fri 07:00-21:00 UTC (the bridge shares the box's CPU: incident 2026-11-02) unless --force.
# The box side runs at nice 19 / idle I/O; the Wine part runs as the mt5 user, the system part as root over
# root-owned paths only (docs/AGENT_STANDARDS.md "Root-run tooling").
set -u
C=${GOLDBOT_SSH_CONF:-$HOME/.ssh/goldbot.conf}
BRAIN=${GOLDBOT_BRAIN:-goldbot-brain}
WORK=${GOLDBOT_BACKUP_TMP:-$HOME/tmp/mt5-box-backup}
STREAM_TIMEOUT_S=${GOLDBOT_STREAM_TIMEOUT_S:-3600}
FORCE=0; MEASURE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --force) FORCE=1 ;;
    --measure) MEASURE=1 ;;
    -*) echo "usage: $0 [--force] [--measure] <box-alias>..."; exit 2 ;;
    *) break ;;
  esac
  shift
done
[ $# -ge 1 ] || { echo "usage: $0 [--force] [--measure] <box-alias>..."; exit 2; }

# tar --exclude patterns, relative to /home/mt5 (GNU tar: * also matches /). Pinned by tests/test_box_backup.py.
WINE_EXCLUDES='--exclude="*/accounts.dat" --exclude="*/bases" --exclude="*/logs" --exclude="*/Logs" \
--exclude="*/Tester" --exclude="*/liveupdate" --exclude="*/Temp" --exclude="*/temp" --exclude="*/__pycache__" \
--exclude="*/.ssh" --exclude="*/.vnc" --exclude="*.secrets.json"'
WINE_CMD="cd /home/mt5 && exec nice -n 19 ionice -c3 tar -cf - $WINE_EXCLUDES .wine"
# root-owned paths only (the globs expand on the box); anything that looks like a secret is left out even there
SYSTEM_EXCLUDES='--exclude="*secret*" --exclude="*token*" --exclude="*.env" --exclude="*.key" --exclude="*.pem"'
SYSTEM_CMD="cd / && set -- && for p in etc/systemd/system/goldbot-* etc/systemd/system/multi-user.target.wants \
etc/systemd/system/timers.target.wants etc/goldbot usr/local/sbin usr/local/libexec/goldbot usr/local/bin/goldbot-mt5 \
etc/needrestart/conf.d/goldbot.conf; do [ -e \"\$p\" ] && set -- \"\$@\" \"\$p\"; done; \
exec nice -n 19 tar -cf - $SYSTEM_EXCLUDES \"\$@\""
# what a part must hold to be worth storing (a usage error or an empty stream lists fine but holds nothing)
MUST_WINE='(^|/)terminal64\.exe$'
MUST_SYSTEM='etc/systemd/system/goldbot-'
# a listing line that must never be in a part (defence in depth over the excludes)
FORBIDDEN_WINE='(^|/)accounts\.dat$|\.secrets\.json$|(^|/)\.ssh/|(^|/)\.vnc/'
FORBIDDEN_SYSTEM='secret|token|\.env$|\.key$|\.pem$'
# Wine keeps the Windows credential store in the prefix's registry (security L1): a prefix holding it is never sent
WINE_REG=.wine/user.reg
WINE_CREDSTORE='Credential Manager'

say() { echo "$*"; }

sha256() {  # <file>: its SHA-256 hex (shasum on the Mac, sha256sum on Linux)
  if command -v shasum >/dev/null 2>&1; then _h=$(shasum -a 256 "$1") || return 1
  elif command -v sha256sum >/dev/null 2>&1; then _h=$(sha256sum "$1") || return 1
  else return 1; fi
  echo "${_h%% *}"
}

market_hours() {  # 0 Mon-Fri 07:00-21:00 UTC
  dow=$(date -u +%u); hr=$(date -u +%H)
  [ "$dow" -le 5 ] && [ "${hr#0}" -ge 7 ] && [ "${hr#0}" -lt 21 ]
}

bounded() {  # <seconds> <command...>: as goldbot-deploy-all's (no timeout(1) on the Mac); 124 when out of time
  _s=$1; shift
  rm -f "$WORK/.timedout"
  "$@" &
  _p=$!
  (
    _sp=""
    trap 'kill $_sp 2>/dev/null; exit 0' TERM
    sleep "$_s" & _sp=$!
    wait "$_sp"
    : > "$WORK/.timedout"
    kill -TERM "$_p" 2>/dev/null; sleep 5; kill -KILL "$_p" 2>/dev/null
  ) < /dev/null > /dev/null 2>&1 &
  _w=$!
  wait "$_p"; _r=$?
  kill -TERM "$_w" 2>/dev/null; wait "$_w" 2>/dev/null
  if [ -e "$WORK/.timedout" ]; then rm -f "$WORK/.timedout"; return 124; fi
  return "$_r"
}

SSH="ssh -F $C -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4"

if [ $MEASURE = 0 ] && [ $FORCE = 0 ] && market_hours; then
  say "held: Mon-Fri 07:00-21:00 UTC the bridge needs the box's CPU; run after 21:00 UTC or at the weekend (--force)"
  exit 75
fi
umask 077
mkdir -p "$WORK"
trap 'rm -f "$WORK"/*.tar "$WORK"/*.list' EXIT
rc=0
for box in "$@"; do
  # a leading "-" would reach ssh as an option (security L3)
  case "$box" in -*|*[!a-z0-9-]*|"") say "$box: not an ssh alias"; rc=1; continue ;; esac
  if [ $MEASURE = 1 ]; then
    # read-only: the prefix's size, and the part the excludes leave out (history caches, logs)
    # shellcheck disable=SC2086 # $SSH is a fixed option list
    bounded 600 $SSH -n "$box" "sudo -u mt5 -H sh -c 'cd /home/mt5 && nice -n 19 du -sh .wine && nice -n 19 find .wine -type d \\( -name bases -o -name logs -o -name Tester -o -name liveupdate \\) -prune -exec du -sc {} + | tail -1'" \
      || { say "$box: measure failed"; rc=1; }
    continue
  fi
  for part in wine system; do
    f="$WORK/$box-$part.tar"
    if [ "$part" = wine ]; then remote="sudo -u mt5 -H sh -c '$WINE_CMD'"; else remote="sudo sh -c '$SYSTEM_CMD'"; fi
    # shellcheck disable=SC2086 # $SSH is a fixed option list
    bounded "$STREAM_TIMEOUT_S" sh -c "$SSH -n $box \"\$1\" > \"\$2\"" _ "$remote" "$f"; r=$?
    # GNU tar exits 1 when a file changed while it was read (a live prefix): a warning, not a broken archive
    if [ $r -ne 0 ] && [ $r -ne 1 ]; then say "$box $part: stream failed (exit $r); nothing sent"; rc=1; continue; fi
    if ! tar -tf "$f" > "$WORK/$box-$part.list" 2>/dev/null; then
      say "$box $part: archive incomplete or unreadable; nothing sent"; rc=1; continue
    fi
    if [ "$part" = wine ]; then forbidden=$FORBIDDEN_WINE; else forbidden=$FORBIDDEN_SYSTEM; fi
    if grep -Eiq "$forbidden" "$WORK/$box-$part.list"; then
      say "$box $part: a credential-like file is in the archive ($(grep -Eic "$forbidden" "$WORK/$box-$part.list") entries); nothing sent"
      rc=1; continue
    fi
    if [ "$part" = wine ]; then must=$MUST_WINE; else must=$MUST_SYSTEM; fi
    if ! grep -Eq "$must" "$WORK/$box-$part.list"; then
      say "$box $part: the archive lacks what it must hold ($must; exit $r); nothing sent"; rc=1; continue
    fi
    if [ "$part" = wine ] && tar -xOf "$f" "$WINE_REG" 2>/dev/null | grep -q "$WINE_CREDSTORE"; then
      say "$box $part: $WINE_REG holds a Windows $WINE_CREDSTORE store; nothing sent"; rc=1; continue
    fi
    n=$(wc -l < "$WORK/$box-$part.list" | tr -d ' '); bytes=$(wc -c < "$f" | tr -d ' ')
    sha=$(sha256 "$f") || { say "$box $part: no sha256 tool (shasum or sha256sum); nothing sent"; rc=1; continue; }
    put="sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.box_backup put --box $box --part $part --bytes $bytes --sha256 $sha'"
    # shellcheck disable=SC2086
    if bounded "$STREAM_TIMEOUT_S" sh -c "$SSH $BRAIN \"\$1\" < \"\$2\"" _ "$put" "$f"; then
      say "$box $part: $n entries, $bytes bytes: stored"
    else
      say "$box $part: $n entries, $bytes bytes: the brain did not store it (state/box_backup_last.json says why)"; rc=1
    fi
    rm -f "$f" "$WORK/$box-$part.list"
  done
done
exit $rc
