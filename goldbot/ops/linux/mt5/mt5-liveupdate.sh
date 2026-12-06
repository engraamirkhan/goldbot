#!/usr/bin/env bash
# mt5-liveupdate.sh <stop-post|apply|status> [<install dir under C:\MT5>]   (MT5 box, run AS USER mt5; installed
# root-owned at /usr/local/libexec/goldbot with mt5-experts-enable.sh by mt5_bootstrap.sh, mt5-box-upgrade.sh and
# mt5-second-terminal.sh)
#
# Incident 2026-12-06 (docs/incidents/2026-12-06-mt5-liveupdate-loop.md): the broker pushed a terminal build. The
# terminal started its updater (`LiveUpdate start "<AppData>\...\liveupdate\terminal64.exe" /update /path:"C:\MT5\..."
# /portable` in its log) and exited 0; systemd then emptied the unit's cgroup (KillMode=control-group), killing the
# updater before it replaced terminal64.exe, so every restart found the old build and did the same again: 42 restarts,
# both ICM bridges down 404 min.
#
# stop-post  ExecStopPost of goldbot-mt5-terminal@.service (no '+': it runs as mt5, never root). systemd has already
#            emptied the cgroup when it runs, so the killed updater is started again HERE, as a child of this hook,
#            inside the unit's stop: the unit stays "deactivating" (no restart, no second terminal) until the updater
#            has exited or WAIT_S passed, then systemd's final kill removes whatever it left (a terminal the updater
#            launched itself) and Restart= starts the new build. Only when ALL hold: the main process exited by
#            itself with status 0 (EXIT_CODE=exited, EXIT_STATUS=0: never on a stop, a crash or a kill), today's
#            terminal log ends in a LiveUpdate line after the last "build N started" line, the updater path in that
#            line has the one shape MetaQuotes uses, and its /path: is this unit's own install.
# apply      the same update by hand, without the exit-status gate (RUNBOOK 'MT5 LiveUpdate loop'): with the
#            terminal unit stopped, `sudo -u mt5 -H env DISPLAY=:99 /usr/local/libexec/goldbot/mt5-liveupdate.sh apply`.
# status     prints "<LiveUpdate starts in the recent log> <1 if one is pending after the last start, else 0>" (read by
#            goldbot-drift-report for health `mt5_terminal:<account>`); "-1 -1" when there is no log to read.
#
# Why this design (SRE, 2026-12-06): KillMode=process would also leave every other Wine child alive after a deliberate
# stop and keeps the updater out of the one-terminal guard of a second install; a root hook (systemd-run into its own
# unit) needs '+' and root parsing an mt5-written log. Re-running the updater inside the stop needs no privilege, no
# new unit and no process outliving the unit, and it is bounded by TimeoutStopSec.
# Prints states and fixed text only. Always exits 0 in stop-post (a hook failure never keeps the terminal down: no
# terminal = no exits managed by the engine); exit 2 on a refusal in apply/status.
set -uo pipefail
export LC_ALL=C
# MT5_ROOT, WINE, WAIT_S and SKIP_RUNNING_CHECK only under GOLDBOT_TEST=1 (the tests): in the unit the tree is always
# mt5's own and the binary the packaged one
if [ "${GOLDBOT_TEST:-}" != 1 ]; then unset MT5_ROOT WINE WAIT_S SKIP_RUNNING_CHECK; fi
MT5_ROOT=${MT5_ROOT:-${HOME:-/home/mt5}/.wine/drive_c/MT5}
WINE=${WINE:-/usr/bin/wine}
# under the unit's TimeoutStopSec=90s, so systemd never kills this hook half-way
WAIT_S=${WAIT_S:-75}
TAIL_BYTES=262144          # even: the log is UTF-16LE, so a tail of an even count starts on a character
log() { echo "mt5-liveupdate: $*"; }

mode=${1-}
INSTALL=${2:-ICMarkets}
case "$mode" in stop-post|apply|status) ;; *) echo "usage: mt5-liveupdate.sh <stop-post|apply|status> [<install dir>]"; exit 2 ;; esac
[[ "$INSTALL" =~ ^[A-Za-z0-9]{1,32}$ ]] || { log "refused: install dir must be letters and digits"; [ "$mode" = stop-post ] && exit 0; exit 2; }
if [ "$(id -u)" -eq 0 ]; then
  log "refused: run as user mt5, not root"; [ "$mode" = stop-post ] && exit 0; exit 2
fi
DIR=$MT5_ROOT/$INSTALL
EXE=$DIR/terminal64.exe

day() {                    # today's (or N days back) date as the terminal names its log
  if [ "${1:-0}" = 0 ]; then date +%Y%m%d; else date -d "-$1 day" +%Y%m%d 2>/dev/null || date -v-"$1"d +%Y%m%d; fi
}
recent_log() {             # yesterday's and today's terminal log, the last TAIL_BYTES of each, as UTF-8 lines
  local f d
  for d in 1 0; do
    f=$DIR/logs/$(day "$d").log
    [ -f "$f" ] && [ ! -L "$f" ] || continue
    tail -c "$TAIL_BYTES" -- "$f" | iconv -c -f UTF-16LE -t UTF-8 2>/dev/null | tr -d '\r'
    echo
  done
}
# "<starts> <pending>" then, when pending, the last LiveUpdate line
scan() {
  recent_log | awk '
    /LiveUpdate start "/ { n++; pending = 1; last = $0 }
    / build [0-9]+ started/ { pending = 0 }
    END { print n + 0, pending + 0; if (pending) print last }'
}

lines=$(scan)
read -r starts pending <<<"${lines%%$'\n'*}"
if [ "$mode" = status ]; then
  if [ -d "$DIR/logs" ]; then echo "${starts:-0} ${pending:-0}"; else echo "-1 -1"; fi
  exit 0
fi

if [ "$mode" = stop-post ]; then
  if [ "${EXIT_CODE:-}" != exited ] || [ "${EXIT_STATUS:-}" != 0 ]; then
    exit 0                 # a stop, a crash or a kill: never an update from here (and nothing to say)
  fi
fi
if [ "${pending:-0}" != 1 ]; then
  [ "$mode" = apply ] && { log "no LiveUpdate pending in the terminal log of $INSTALL: nothing to do"; exit 2; }
  exit 0                   # an ordinary exit 0 (closed from its menu): the unit restarts it as before
fi
line=${lines#*$'\n'}
re='LiveUpdate start "([A-Za-z]:\\users\\[A-Za-z0-9._-]{1,32}\\AppData\\Roaming\\MetaQuotes\\Terminal\\[0-9A-Fa-f]{32}\\liveupdate\\terminal64\.exe)" /update /path:"([^"]{1,120})"( /portable)?[[:space:]]*$'
if ! [[ $line =~ $re ]]; then
  log "a LiveUpdate is pending for $INSTALL, but its line is not in the known form; not run (RUNBOOK 'MT5 LiveUpdate loop')"
  [ "$mode" = apply ] && exit 2; exit 0
fi
updater=${BASH_REMATCH[1]}
path=${BASH_REMATCH[2]}
portable=${BASH_REMATCH[3]# }
want="C:\\MT5\\$INSTALL"
lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
if [ "$(lower "$path")" != "$(lower "$want")" ]; then
  log "a LiveUpdate is pending, but for another install than $INSTALL; not run"
  [ "$mode" = apply ] && exit 2; exit 0
fi
if [ -z "${SKIP_RUNNING_CHECK:-}" ] && pgrep -u "$(id -u)" -f "MT5.$INSTALL.[t]erminal64[.]exe" >/dev/null; then
  log "a terminal of $INSTALL is running: the updater cannot replace it; not run (stop the terminal unit first)"
  [ "$mode" = apply ] && exit 2; exit 0
fi

stamp() { stat -c '%s %Y' -- "$EXE" 2>/dev/null || stat -f '%z %m' -- "$EXE" 2>/dev/null || echo none; }
before=$(stamp)
log "LiveUpdate pending for $INSTALL after an exit 0: running the updater in this stop (at most $WAIT_S s)"
args=(/update "/path:$want")
[ -z "$portable" ] || args+=(/portable)
"$WINE" "$updater" "${args[@]}" >/dev/null 2>&1 &
pid=$!
waited=0
while kill -0 "$pid" 2>/dev/null && [ "$waited" -lt "$WAIT_S" ]; do
  sleep 1
  waited=$((waited + 1))
done
if kill -0 "$pid" 2>/dev/null; then
  log "the updater still runs after $WAIT_S s; left to the unit's stop (the next start tries again)"
fi
if [ "$(stamp)" != "$before" ]; then
  log "terminal64.exe of $INSTALL replaced after ${waited} s: the next start runs the new build"
  exit 0
fi
log "terminal64.exe of $INSTALL NOT replaced after ${waited} s (RUNBOOK 'MT5 LiveUpdate loop')"
[ "$mode" = apply ] && exit 1
exit 0
