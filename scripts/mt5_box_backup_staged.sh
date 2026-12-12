#!/bin/sh
# mt5_box_backup_staged.sh [--force] <box-alias>: the wine part of scripts/mt5_box_backup.sh over links that reset a
# long single ssh stream (P9-GRACE-FALLBACK, 2026-12-11: every Mac->box->brain stream of a 3-4 GB prefix broke).
# Same tar command, excludes and checks (read from mt5_box_backup.sh, so they never drift); only the transfer differs:
#   box: tar to a private stage file, detached from the ssh session -> operator: rsync --partial pull, retried, SHA-256
#   equal to the box's -> the same credential / terminal64.exe / Credential Manager checks -> rsync --partial push to
#   the brain, retried, SHA-256 equal -> the brain stores it from its local file (goldbot.ops.box_backup put re-checks
#   byte count and SHA-256). Stage files are private (umask 077, dir 700) and removed after the store.
# The system part is small and goes through scripts/mt5_box_backup.sh as before.
# Held Mon-Fri 07:00-21:00 UTC unless --force (the bridge shares the box's CPU).
set -u
C=${GOLDBOT_SSH_CONF:-$HOME/.ssh/goldbot.conf}
BRAIN=${GOLDBOT_BRAIN:-goldbot-brain}
W=${GOLDBOT_BACKUP_TMP:-$HOME/tmp/mt5-box-backup}
HERE=$(cd "$(dirname "$0")" && pwd)
SSH="ssh -F $C -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=4"
STAGE=${GOLDBOT_STAGE_DIR:-/var/tmp/gb-backup}
# it reaches remote shells unquoted (rm -f $STAGE/wine.*): an absolute path of plain characters only (security L2)
case "$STAGE" in /*/*) ;; *) echo "GOLDBOT_STAGE_DIR must be an absolute path below /"; exit 2 ;; esac
case "$STAGE" in *[!A-Za-z0-9/_.-]*|*..*) echo "GOLDBOT_STAGE_DIR: only A-Za-z0-9/_.- allowed"; exit 2 ;; esac
FORCE=0
[ "${1:-}" = --force ] && { FORCE=1; shift; }
[ $# -eq 1 ] || { echo "usage: $0 [--force] <box-alias>"; exit 2; }
case "$1" in -*|*[!a-z0-9-]*|"") echo "$1: not an ssh alias"; exit 2 ;; esac
dow=$(date -u +%u); hr=$(date -u +%H)
if [ $FORCE = 0 ] && [ "$dow" -le 5 ] && [ "${hr#0}" -ge 7 ] && [ "${hr#0}" -lt 21 ]; then
  echo "held: Mon-Fri 07:00-21:00 UTC the bridge needs the box's CPU; run after 21:00 UTC or at the weekend (--force)"
  exit 75
fi
umask 077; mkdir -p "$W"
# the excludes, the command and the checks come from the single-stream script
# (assignments only: a block that does not end at WINE_CREDSTORE= would be the rest of that script, so it is refused)
consts=$(sed -n '/^WINE_EXCLUDES=/,/^WINE_CREDSTORE=/p' "$HERE/mt5_box_backup.sh")
case "$(printf '%s\n' "$consts" | tail -n 1)" in WINE_CREDSTORE=*) ;; *) echo "mt5_box_backup.sh constants not found"; exit 2 ;; esac
eval "$consts"

sha256() {  # <file>: its SHA-256 hex (shasum on the Mac, sha256sum on Linux)
  if command -v shasum >/dev/null 2>&1; then _h=$(shasum -a 256 "$1") || return 1
  else _h=$(sha256sum "$1") || return 1; fi
  echo "${_h%% *}"
}

retry_rsync() {  # <src> <dst>
  i=0
  while [ $i -lt 40 ]; do
    rsync --partial --timeout=120 -e "$SSH" "$1" "$2" && return 0
    i=$((i+1)); echo "  rsync retry $i"; sleep "${GOLDBOT_RETRY_SLEEP_S:-10}"
  done
  return 1
}

box=$1
f="$W/$box-wine.tar"
STAGED=0; PUSHED=0; DONE=0
cleanup() {  # local copies always; the box's and the brain's stage files on any failure (they name broker accounts)
  rm -f "$f" "$f.list" "$W/$box-stage.sh"
  [ "$DONE" = 1 ] && return
  [ "$STAGED" = 1 ] && $SSH -n "$box" "rm -f $STAGE/wine.* $STAGE/stage.sh" >/dev/null 2>&1
  [ "$PUSHED" = 1 ] && $SSH -n "$BRAIN" "rm -f $STAGE/$box-wine.tar" >/dev/null 2>&1
  return 0
}
trap cleanup EXIT
echo "== $box $(date -u +%H:%M)"
# 1. stage on the box, detached from this ssh session
# one status file, written last and atomically: "<tar exit> <sha256>" (an empty sha256 means the hash failed)
{ echo "sudo -u mt5 -H sh -c '$WINE_CMD' > $STAGE/wine.tar 2> $STAGE/wine.err; r=\$?"
  echo "h=\$(sha256sum $STAGE/wine.tar | cut -d' ' -f1); echo \"\$r \$h\" > $STAGE/wine.st.tmp; mv $STAGE/wine.st.tmp $STAGE/wine.st"
} > "$W/$box-stage.sh"
# before the job starts, synchronously: our own private directory, no other job holding the lock, the old files
# gone (never a stale status), and room for a copy of the prefix (1.5x) on the disk the bridge runs on
pre="mkdir -p $STAGE && [ -O $STAGE ] && [ ! -L $STAGE ] && chmod 700 $STAGE || { echo 'stage dir not ours'; exit 3; }
flock -n $STAGE/lock true || { echo 'another backup job runs on this box'; exit 3; }
rm -f $STAGE/wine.* $STAGE/stage.sh
need=\$(sudo -u mt5 -H du -sk /home/mt5/.wine | cut -f1); avail=\$(df -Pk $STAGE | awk 'NR==2 {print \$4}')
[ \"\$avail\" -gt \$((need * 3 / 2)) ] || { echo \"only \$avail KB free for a \$need KB prefix\"; exit 3; }
cat > $STAGE/stage.sh"
$SSH "$box" "$pre" < "$W/$box-stage.sh" || { echo "$box: staging refused or failed"; exit 1; }
STAGED=1
$SSH -n "$box" "nohup flock -n $STAGE/lock sh $STAGE/stage.sh >/dev/null 2>&1 &" || { echo "$box: stage start failed"; exit 1; }
st=""
while [ -z "$st" ]; do
  sleep "${GOLDBOT_POLL_S:-20}"
  polls=$((${polls:-0}+1)); [ $polls -le 360 ] || { echo "$box: staging took over 2 h"; exit 1; }
  st=$($SSH -n "$box" "cat $STAGE/wine.st 2>/dev/null") || st=""
done
# shellcheck disable=SC2086 # two words: the tar exit code and the sha256
set -- $st
[ $# -eq 2 ] || { echo "$box: staging wrote no sha256 ($st)"; exit 1; }
trc=$1; bsha=$2
echo "  staged: tar rc $trc sha $bsha"
[ "$trc" = 0 ] || [ "$trc" = 1 ] || { echo "$box: tar failed rc $trc"; exit 1; }
# 2. pull
retry_rsync "$box:$STAGE/wine.tar" "$f" || { echo "$box: pull failed"; exit 1; }
msha=$(sha256 "$f")
[ "$msha" = "$bsha" ] || { echo "$box: sha mismatch after pull"; exit 1; }
# 3. the same checks as the repo script
tar -tf "$f" > "$f.list" 2>/dev/null || { echo "$box: archive unreadable"; exit 1; }
if grep -Eiq "$FORBIDDEN_WINE" "$f.list"; then echo "$box: credential-like file in archive; not sent"; exit 1; fi
grep -Eq "$MUST_WINE" "$f.list" || { echo "$box: no terminal64.exe; not sent"; exit 1; }
if tar -xOf "$f" "$WINE_REG" 2>/dev/null | grep -q "$WINE_CREDSTORE"; then echo "$box: credential store in registry; not sent"; exit 1; fi
n=$(wc -l < "$f.list" | tr -d ' '); bytes=$(wc -c < "$f" | tr -d ' ')
echo "  checks ok: $n entries $bytes bytes"
# 4. push to the brain
$SSH -n "$BRAIN" "mkdir -p $STAGE && [ -O $STAGE ] && [ ! -L $STAGE ] && chmod 700 $STAGE" || { echo "brain stage dir not ours"; exit 1; }
PUSHED=1
retry_rsync "$f" "$BRAIN:$STAGE/$box-wine.tar" || { echo "$box: push failed"; exit 1; }
rsha=$($SSH -n "$BRAIN" "sha256sum $STAGE/$box-wine.tar | cut -d' ' -f1")
[ "$rsha" = "$bsha" ] || { echo "$box: sha mismatch on brain"; exit 1; }
# 5. store on the brain from its local file (no network in the stream)
if $SSH -n "$BRAIN" "sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.box_backup put --box $box --part wine --bytes $bytes --sha256 $bsha' < $STAGE/$box-wine.tar"; then
  echo "$box wine: $n entries, $bytes bytes: stored $(date -u +%H:%M)"
  DONE=1
  $SSH -n "$BRAIN" "rm -f $STAGE/$box-wine.tar"; $SSH -n "$box" "rm -f $STAGE/wine.* $STAGE/stage.sh"
else
  echo "$box wine: brain did not store it"; exit 1
fi
