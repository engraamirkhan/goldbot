#!/usr/bin/env bash
# mt5-liveupdate.sh <stop-post|apply|status> [<install dir under C:\MT5>]   (MT5 box, run AS USER mt5; installed
# root-owned at /usr/local/libexec/goldbot with mt5-experts-enable.sh by mt5_bootstrap.sh, mt5-box-upgrade.sh and
# mt5-second-terminal.sh)
#
# Incident 2026-12-06 (docs/incidents/2026-12-06-mt5-liveupdate-loop.md): the broker pushed a terminal build. The
# terminal started its updater (a log line with source `LiveUpdate`, message `start "<AppData>\...\liveupdate\
# terminal64.exe" /update /path:"C:\MT5\..." /portable`) and exited 0; systemd then emptied the unit's cgroup (KillMode=control-group), killing the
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
GIVEN=${2:+1}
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
# "<starts> <pending>" then, when pending, the last LiveUpdate line. Only lines in the terminal's own log layout count
# (read from a real box log, icm2 2026-12-06): code, level, time, SOURCE, message, CRLF. The updater line has source
# `LiveUpdate` and a message starting `start "`; the build line has source `Terminal`
#   CJ<TAB>0<TAB>00:53:22.105<TAB>LiveUpdate<TAB>start "C:\users\mt5\...\liveupdate\terminal64.exe" /update /path:"C:\MT5\ICMarkets" /portable
#   OS<TAB>0<TAB>07:26:42.054<TAB>Terminal<TAB>MetaTrader 5 x64 build 6380 started for MetaQuotes Ltd.
# so an expert's or a symbol's message holding the same words cannot start or hide an update (security review LOW-1).
# Starts are counted since the last change of build: the ones before it have landed (code review LOW-3). CR is
# stripped in recent_log. No {n} intervals here: mawk on Ubuntu 22.04 lacks them.
PREFIX_AWK='^[A-Z0-9][A-Z0-9]\t[0-9]+\t[0-9][0-9]:[0-9][0-9]:[0-9][0-9][.][0-9][0-9][0-9]\t'
scan() {
  recent_log | awk -v pre="$PREFIX_AWK" '
    { sub("^\357\273\277", ""); sub("\r$", "") }      # the BOM before a log file'"'"'s first line; a CR left over
    $0 ~ (pre "LiveUpdate\tstart \"") { n++; pending = 1; last = $0 }
    $0 ~ (pre "Terminal\t.* build [0-9]+ started") {
      match($0, / build [0-9]+ started/); b = substr($0, RSTART + 7, RLENGTH - 15)
      if (build != "" && b != build) n = 0
      build = b; pending = 0 }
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
# Code review MEDIUM-1: without an install dir the template means ICMarkets, but on a box with a second install whose
# drop-in predates this hook it would also run in that install's unit: refuse, never guess
if [ -z "$GIVEN" ]; then
  installs=$(find "$MT5_ROOT" -mindepth 2 -maxdepth 2 -name terminal64.exe -type f 2>/dev/null | wc -l | tr -d ' ')
  if [ "${installs:-0}" -gt 1 ]; then
    log "more than one MT5 install on this box and no install dir given: not run (re-run mt5-instance.sh for both accounts; RUNBOOK 'MT5 LiveUpdate loop')"
    [ "$mode" = apply ] && exit 2; exit 0
  fi
fi
if [ "${pending:-0}" != 1 ]; then
  [ "$mode" = apply ] && { log "no LiveUpdate pending in the terminal log of $INSTALL: nothing to do"; exit 2; }
  exit 0                   # an ordinary exit 0 (closed from its menu): the unit restarts it as before
fi
line=${lines#*$'\n'}
# anchored on the log's columns with source LiveUpdate; drive C:, user mt5, MT5's upper-case data-folder id (security
# review LOW-1); a trailing CR is allowed
TAB=$'\t'
re="^[A-Z0-9]{2}${TAB}[0-9]+${TAB}[0-9]{2}:[0-9]{2}:[0-9]{2}\\.[0-9]{3}${TAB}LiveUpdate${TAB}"
re+='start "(C:\\users\\mt5\\AppData\\Roaming\\MetaQuotes\\Terminal\\([0-9A-F]{32})\\liveupdate\\terminal64\.exe)" /update /path:"([^"]{1,120})"( /portable)?[[:space:]]*$'
if ! [[ $line =~ $re ]]; then
  log "a LiveUpdate is pending for $INSTALL, but its line is not in the known form; not run (RUNBOOK 'MT5 LiveUpdate loop')"
  [ "$mode" = apply ] && exit 2; exit 0
fi
updater=${BASH_REMATCH[1]}
hash=${BASH_REMATCH[2]}
path=${BASH_REMATCH[3]}
portable=${BASH_REMATCH[4]# }
want="C:\\MT5\\$INSTALL"
lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
upper() { printf '%s' "$1" | tr '[:lower:]' '[:upper:]'; }
md5hex() { if command -v md5sum >/dev/null; then md5sum | cut -d' ' -f1; else md5 -q; fi; }
# MT5 names a terminal's data folder by the MD5 of its install path, upper-cased, in UTF-16LE (the 2026-12-06 folder
# 81CC3FB1... is that of C:\MT5\ICMarkets): the updater must be this install's own
if [ "$hash" != "$(upper "$(upper "$want" | iconv -f UTF-8 -t UTF-16LE | md5hex)")" ]; then
  log "a LiveUpdate is pending, but not this install's updater (another data folder); not run"
  [ "$mode" = apply ] && exit 2; exit 0
fi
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
