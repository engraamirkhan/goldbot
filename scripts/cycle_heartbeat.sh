#!/bin/sh
# Tell the brain that an unattended work cycle ended well (health check work_cycle, goldbot/ops/checks/work_cycle.py).
#   scripts/cycle_heartbeat.sh <cycle log> <exit code>
#   scripts/cycle_heartbeat.sh --print <cycle log> <exit code>    print the record, send nothing
# Sends nothing for a run that failed: the age of the last good run is what the check judges. Carries two dates, never
# the log. GOLDBOT_SSH_CONFIG and GOLDBOT_BRAIN override the ssh config file and the host alias.
set -eu
print=0
if [ "${1:-}" = --print ]; then print=1; shift; fi
[ $# = 2 ] || { echo "usage: scripts/cycle_heartbeat.sh [--print] <cycle log> <exit code>" >&2; exit 2; }
log=$1 rc=$2
[ -r "$log" ] || { echo "cycle_heartbeat: cannot read $log, nothing sent" >&2; exit 2; }
[ "$rc" = 0 ] || { echo "cycle_heartbeat: run ended with $rc, nothing sent"; exit 0; }
# the CLI's own line at the top of the log: "Warning: this sign-in ends between 2026-12-31 and 2027-01-03 (...)". Inside
# that window it reads "this sign-in can end at any time from now until <date>": that, and any wording not known here,
# means today, so the most urgent warning never reads as none. Only the first lines are read, so a run that writes
# about the warning is not taken for one
warning=$(head -n 5 "$log" | grep -m 1 '^Warning: this sign-in' || true)
ends=$(printf '%s\n' "$warning" | sed -nE 's/^Warning: this sign-in ends between ([0-9]{4}-[0-9]{2}-[0-9]{2}).*/\1/p')
if [ -n "$warning" ] && [ -z "$ends" ]; then ends=$(date -u +%Y-%m-%d); fi
if [ -n "$ends" ]; then ends="\"$ends\""; else ends=null; fi
rec="{\"ended_at\":\"$(date -u +%Y-%m-%dT%H:%M:%SZ)\",\"signin_ends\":$ends}"
if [ "$print" = 1 ]; then echo "$rec"; exit 0; fi
printf '%s\n' "$rec" | ssh -F "${GOLDBOT_SSH_CONFIG:-$HOME/.ssh/goldbot.conf}" -o BatchMode=yes -o ConnectTimeout=20 \
  "${GOLDBOT_BRAIN:-goldbot-brain}" \
  'sudo -u goldbot sh -c "cat > /opt/goldbot/state/cycle_last.json.tmp && mv -f /opt/goldbot/state/cycle_last.json.tmp /opt/goldbot/state/cycle_last.json"'
echo "cycle_heartbeat: sent $rec"
