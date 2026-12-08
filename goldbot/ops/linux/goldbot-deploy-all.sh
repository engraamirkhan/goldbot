#!/bin/sh
# goldbot-deploy-all <sha> [--now] [--live-fault "<reason>"] [hosts...]: deploy a main commit to the goldbot hosts,
# MT5 boxes first (one at a time, the canary box first), brain last, then print the per-account rule-4 check.
# Installed as ~/bin/goldbot-deploy-all on the operator machine (Mac or the ops VM):
#   install -m 755 goldbot/ops/linux/goldbot-deploy-all.sh ~/bin/goldbot-deploy-all
# Owner authorised Claude to run deploys itself on 2026-11-20. Rules (incidents/reviews 2026-11-20, red-team 2026-12-07):
#  * never restart anything after goldbot-deploy: its watcher rolls back on any restart within 90 s; wait it out.
#  * open the brain's deploy window first so the deploy's own tick_errors/bridge_compat alerts are held (ADR 0094).
#  * --now only for safety fixes, and only with --live-fault "<reason>" (goldbot-deploy refuses a bare --now): MT5
#    bridge-changing deploys are otherwise refused 07:00-21:00 UTC Mon-Fri (exit 75), and brain engine restarts
#    07:00-10:00 and 12:30-15:30 UTC Mon-Fri (exit 75). The reason is recorded in every host's deploys.jsonl.
#  * if ANY MT5 box does not reach the target, the remaining boxes and the brain are held (trading-safety M1: a
#    brain ahead of its bridges can disagree on magic numbers, sizing or exit policy; CTO rule 3: stagger).
#  * every ssh is bounded (red-team F8, 12-06: an ssh that never returned after the box finished skipped every
#    other host): ConnectTimeout 15 s, keepalive 15 s x 4, and HOST_TIMEOUT_S (600 s) for the whole host; the brain
#    HOST_TIMEOUT_S + BRAIN_ENGINES x ENGINE_PASS_S (trading-safety TS3: its deploy waits for the canary engine's
#    passes, ENGINE_PASS_S as goldbot-deploy.sh). A timed out host is judged by its own record (state/deploys.jsonl)
#    and its checkout, never assumed done.
#  * a host argument is an ssh alias ([a-z0-9-], never starting with "-": security L3), else nothing runs.
#  * rule 4 (CTO): RULE4_AFTER_S (600 s) after the brain's record, the per-account check
#    (python -m goldbot.ops.deploy_check) is printed into the deploy log. PENDING is re-checked once at the time the
#    check names (recheck_at: when the decisions item can be judged; after the daily break for an evening deploy;
#    2026-12-08) when that is within RULE4_RECHECK_MAX_S, else after RULE4_RECHECK_S when it names none; a later one
#    is scheduled on the brain as a one-shot transient systemd timer (`systemd-run --on-calendar=@<recheck_at>`, as
#    the goldbot user like goldbot-run-job@) running `deploy_check --alert`, which sends a PENDING or FAIL result to
#    Telegram (the notice path); if that cannot be scheduled the exact command is printed. FAIL is reported with the
#    rollback command for what this run changed: the brain's only when it reported `deployed`; the boxes' (each one
#    whose checkout moved to the target, a timed-out one included) when the brain was held, not in the hosts or
#    "already running"; both when unsure (the brain timed out or failed, or "already running" while deploy_check saw
#    engines restarted by the deploy: the approval timer applied the same sha). The operator decides; nothing rolls
#    back by itself here. Total: RULE4_AFTER_S + up to RULE4_RECHECK_MAX_S + 2 x 300 s for the checks. The scheduled
#    unit is hardened as goldbot-run-job@ and collected when done; its alert carries `--hint brain|boxes|both` and the
#    changed boxes' aliases. Exit 3 = PENDING with the recheck scheduled (and nothing else wrong), 1 = any other fault.
set -u
usage() { echo "usage: goldbot-deploy-all <sha> [--now] [--live-fault \"<reason>\"] [hosts...]"; exit 2; }
[ $# -ge 1 ] || usage
REPO=${GOLDBOT_REPO:-$HOME/myproject/goldbot}
C=${GOLDBOT_SSH_CONF:-$HOME/.ssh/goldbot.conf}
HOST_TIMEOUT_S=${GOLDBOT_HOST_TIMEOUT_S:-600}
ENGINE_PASS_S=${GOLDBOT_ENGINE_PASS_S:-240}            # = goldbot-deploy.sh ENGINE_PASS_S
BRAIN_ENGINES=${GOLDBOT_BRAIN_ENGINES:-4}              # engines on the brain, rounded up (icm-probe, icm-demo, vantage-demo)
BRAIN_TIMEOUT_S=$((HOST_TIMEOUT_S + BRAIN_ENGINES * ENGINE_PASS_S))
SHORT_TIMEOUT_S=${GOLDBOT_SHORT_TIMEOUT_S:-60}
RULE4_AFTER_S=${GOLDBOT_RULE4_AFTER_S:-600}
RULE4_RECHECK_S=${GOLDBOT_RULE4_RECHECK_S:-420}           # PENDING without a named time: one recheck this much later
RULE4_RECHECK_MAX_S=${GOLDBOT_RULE4_RECHECK_MAX_S:-1800}  # wait at most this for a named time; later: print the command
BRAIN_SETTLE_S=${GOLDBOT_BRAIN_SETTLE_S:-100}          # the brain watcher's 90 s, before reading what runs
KILL_GRACE_S=5
SHA=$(git -C "$REPO" rev-parse --verify "$1^{commit}" 2>/dev/null) || { echo "unknown commit $1 (git fetch first)"; exit 2; }
shift
NOW=""; FAULT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --now) NOW="--now" ;;
    --live-fault) [ $# -ge 2 ] && [ -n "$2" ] || usage; FAULT=$2; shift ;;
    -*) usage ;;
    *) break ;;
  esac
  shift
done
if [ -n "$NOW" ] && [ -z "$FAULT" ]; then echo "--now needs --live-fault \"<reason>\" (recorded on every host)"; exit 2; fi
# the canary box (icm-probe, least at stake) first; then the other boxes; the brain last
HOSTS=${*:-${GOLDBOT_DEPLOY_HOSTS:-goldbot-mt5-probe2 goldbot-mt5-icm2 goldbot-mt5-vantage goldbot-brain}}
for h in $HOSTS; do
  case "$h" in -*|*[!a-z0-9-]*|"") echo "$h: not an ssh alias"; exit 2 ;; esac
done
LOG=${GOLDBOT_DEPLOY_LOGS:-$HOME/tmp}/deploy-$(date -u +%Y%m%dT%H%M)-$(echo "$SHA" | cut -c1-8); mkdir -p "$LOG"
short=$(echo "$SHA" | cut -c1-8)
# a reason goes to the remote command line: printable, no quotes, no shell metacharacters (goldbot-deploy filters it
# again before it writes its record)
FAULT=$(printf '%s' "$FAULT" | LC_ALL=C tr -cd 'A-Za-z0-9 ._,:/+-' | cut -c1-120)
FLAGS=$NOW; [ -z "$FAULT" ] || FLAGS="$FLAGS --live-fault '$FAULT'"

say() { echo "$*" | tee -a "$LOG/summary.log"; }

# bounded <seconds> <out file> <command...>: run the command with its output in the file; TERM after <seconds>, KILL
# KILL_GRACE_S later. Returns the command's status, or 124 when it ran out of time (as timeout(1); the Mac has none).
bounded() {
  _s=$1; _o=$2; shift 2
  rm -f "$_o.timedout"
  "$@" > "$_o" 2>&1 &
  _p=$!
  (
    _sp=""
    trap 'kill $_sp 2>/dev/null; exit 0' TERM   # set before the sleep starts: an early TERM leaves no sleeper
    sleep "$_s" & _sp=$!
    wait "$_sp"
    : > "$_o.timedout"
    kill -TERM "$_p" 2>/dev/null
    sleep "$KILL_GRACE_S"
    kill -KILL "$_p" 2>/dev/null
  ) < /dev/null > /dev/null 2>&1 &
  _w=$!
  wait "$_p"; _r=$?
  kill -TERM "$_w" 2>/dev/null; wait "$_w" 2>/dev/null
  if [ -e "$_o.timedout" ]; then rm -f "$_o.timedout"; return 124; fi
  return "$_r"
}

# rssh <seconds> <out file> <host> <remote command>: ssh that cannot hang (red-team F8)
rssh() {
  _t=$1; _f=$2; _h=$3; shift 3
  bounded "$_t" "$_f" ssh -n -F "$C" -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 \
    -o ServerAliveCountMax=4 "$_h" "$@"
}

head_of() {  # $1 host: the 8-char commit its checkout is on, or "unknown"
  if rssh "$SHORT_TIMEOUT_S" "$LOG/$1.head" "$1" 'git -c safe.directory=/opt/goldbot -C /opt/goldbot rev-parse --short=8 HEAD'; then
    tail -1 "$LOG/$1.head" | tr -cd '0-9a-f' | cut -c1-8
  else
    echo unknown
  fi
}

record_says_deployed() {  # $1 host: its last deploys.jsonl record deployed $SHA (the readable copy in state/)
  rssh "$SHORT_TIMEOUT_S" "$LOG/$1.record" "$1" 'tail -1 /opt/goldbot/state/deploys.jsonl' || return 1
  grep -q "\"to\":\"$SHA\"" "$LOG/$1.record" && grep -qE '"result":"(deployed|deployed_degraded)"' "$LOG/$1.record"
}

t_start=$(date +%s)
since=""
if rssh "$SHORT_TIMEOUT_S" "$LOG/window.log" goldbot-brain \
  "date +%s && sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.deploy_window open --minutes 30'"; then
  since=$(head -1 "$LOG/window.log" | tr -cd '0-9')
else
  say "note: deploy window not opened (exit $?: brain unreachable or module not deployed yet)"
fi
rc=0; held=0
changed_boxes=""      # MT5 boxes whose checkout this run moved (deployed, or timed out on the target): rule-4 rollback
brain="no"            # did this run deploy the brain: yes | no | unsure (timed out, failed, refused) - rule-4 advice
brain_why="not in this run's hosts"
for h in $HOSTS; do
  if [ $held -ne 0 ]; then
    say "$h HELD: an MT5 box is not on $short (trading-safety M1, CTO rule 3)"; rc=1
    [ "$h" != goldbot-brain ] || brain_why="held"
    continue
  fi
  t0=$(date +%s)
  limit=$HOST_TIMEOUT_S; [ "$h" != goldbot-brain ] || limit=$BRAIN_TIMEOUT_S
  rssh "$limit" "$LOG/$h.log" "$h" "sudo goldbot-deploy $SHA $FLAGS"; r=$?
  took=$(( $(date +%s) - t0 ))
  [ $r -ne 0 ] && rc=1
  if [ $r -eq 124 ]; then
    say "$h TIMED OUT after ${took} s (ssh did not return; the box's deploy itself ignores the hang-up and finishes)"
  else
    say "$h exit=$r ${took}s $(grep -E '^deployed|^failed|already running|rolled|refused' "$LOG/$h.log" | tail -1 | cut -c1-160)"
  fi
  if [ "$h" = goldbot-brain ]; then
    if grep -q '^deployed' "$LOG/$h.log" 2>/dev/null; then brain="yes"
    elif grep -q 'already running' "$LOG/$h.log" 2>/dev/null; then brain_why="already running"
    else brain="unsure"; brain_why="its deploy did not report deployed (exit $r)"
    fi
  fi
  case "$h" in goldbot-mt5-*)
    now=$(head_of "$h")
    if [ "$now" = "$short" ] && ! grep -q 'already running' "$LOG/$h.log" 2>/dev/null; then
      changed_boxes="$changed_boxes $h"
    fi
    if [ "$now" != "$short" ]; then
      held=1
    elif [ $r -eq 124 ] && ! record_says_deployed "$h"; then
      say "$h: checkout on $short but its last record is not a deploy of it: $(cut -c1-200 "$LOG/$h.record" 2>/dev/null)"
      held=1
    fi;;
  esac
done
case " $HOSTS " in *" goldbot-brain "*) [ $held -eq 0 ] && sleep "$BRAIN_SETTLE_S";; esac
for h in $HOSTS; do say "$h now $(head_of "$h")"; done
say "deploy took $(( $(date +%s) - t_start )) s"

# rule 4 (CTO): verify trading per account about 10 minutes after the deploy
if [ "$RULE4_AFTER_S" = off ]; then
  say "rule 4: skipped (GOLDBOT_RULE4_AFTER_S=off)"
elif ! grep -qE "^deployed|TIMED OUT" "$LOG"/*.log 2>/dev/null; then
  say "rule 4: nothing was deployed in this run; not checked"
else
  if [ -z "$since" ]; then
    say "rule 4: NOT CHECKED (the brain's clock could not be read at the start)"; rc=1
  else
    sleep "$RULE4_AFTER_S"
    check="sudo -u goldbot -H bash -c 'cd /opt/goldbot && .venv/bin/python -m goldbot.ops.deploy_check --since $since'"
    rssh 300 "$LOG/rule4.log" goldbot-brain "$check"; r4=$?
    if [ "$brain" = no ] && [ "$brain_why" = "already running" ] && grep -q '(restarted by the deploy)' "$LOG/rule4.log"; then
      brain="unsure"; brain_why="already running, but engines restarted after the deploy started (the approval timer?)"
    fi
    # the rollback hint for a scheduled recheck's alert (SRE D4): fixed tokens and the boxes' validated ssh aliases only
    case "$brain" in yes) hint="--hint brain" ;; no) hint="--hint boxes" ;; *) hint="--hint both" ;; esac
    [ "$brain" = yes ] || for h in $changed_boxes; do hint="$hint --box $h"; done
    sched=""
    if [ $r4 -eq 3 ]; then
      at=$(sed -n 's/.*(recheck_at=\([0-9][0-9]*\)).*/\1/p' "$LOG/rule4.log" | tail -1)
      if [ -n "$at" ]; then wait_s=$((at - $(date +%s))); [ "$wait_s" -ge 0 ] || wait_s=0; else wait_s=$RULE4_RECHECK_S; fi
      if [ "$wait_s" -le "$RULE4_RECHECK_MAX_S" ]; then
        sleep "$wait_s"
        rssh 300 "$LOG/rule4.log" goldbot-brain "$check"; r4=$?
      else
        # SRE F1 (2026-12-08): too late to wait for; a one-shot transient timer on the brain (as the run-job unit: user,
        # directory, environment) runs the check at recheck_at on the brain's clock and alerts PENDING / FAIL by Telegram
        # hardened as goldbot-run-job@.service (SRE D6); --collect: a failed transient unit does not pile up (D1)
        sched="sudo systemd-run --unit=goldbot-rule4-$since --on-calendar=@$at --collect --timer-property=AccuracySec=1s -p User=goldbot -p WorkingDirectory=/opt/goldbot -p 'Environment=PYTHON_KEYRING_BACKEND=keyring.backends.fail.Keyring GOLDBOT_ALLOW_PLAINTEXT=1' -p Nice=10 -p OOMScoreAdjust=500 -p NoNewPrivileges=true -p ProtectSystem=strict -p 'ReadWritePaths=/opt/goldbot/state /opt/goldbot/logs /opt/goldbot/data /opt/goldbot/models /var/lib/goldbot -/opt/goldbot/raw' -p PrivateTmp=true /opt/goldbot/.venv/bin/python -m goldbot.ops.deploy_check --since $since --alert $hint"
        if rssh "$SHORT_TIMEOUT_S" "$LOG/rule4-schedule.log" goldbot-brain "$sched"; then sched="ok"; else sched="failed"; fi
      fi
    fi
    tee -a "$LOG/summary.log" < "$LOG/rule4.log"
    case $r4 in
      0) say "rule 4: PASS on every account" ;;
      3) when=$(sed -n 's/.*re-check after \(.*\) UTC (recheck_at=.*/\1/p' "$LOG/rule4.log" | tail -1)
         head4="rule 4: PENDING until ${when:-the next 15m close} UTC (no expected decision close yet: quiet window before or after the daily break, or market closed)"
         by_hand="ssh -F $C goldbot-brain \"$check\""
         case "$sched" in
           ok) say "$head4: scheduled on the brain at that time (unit goldbot-rule4-$since); a PENDING or FAIL result is sent to Telegram. The timer is lost if the brain reboots before then; \`systemctl list-timers 'goldbot-rule4-*'\` shows it. By hand: $by_hand"
               [ $rc -ne 0 ] || rc=3 ;;   # SRE D2: PENDING with the recheck scheduled is its own exit code
           failed) say "$head4: the recheck was NOT scheduled on the brain ($(tail -1 "$LOG/rule4-schedule.log" 2>/dev/null | cut -c1-120)). Check again then with: $by_hand"; rc=1 ;;
           *) say "$head4. Check again then with: $by_hand"; rc=1 ;;
         esac ;;
      *) brain_rb="roll back the brain with ssh goldbot-brain 'sudo goldbot-deploy --rollback <previous sha>'"
         case "$brain" in
           yes) say "rule 4: NOT MET (exit $r4). CTO rule 4: $brain_rb and verify trading resumes" ;;
           no) say "rule 4: NOT MET (exit $r4). CTO rule 4: the brain was not deployed by this run ($brain_why), so do not roll it back; roll back the box(es) this run changed (RUNBOOK 'Going back by hand') and verify trading resumes:" ;;
           *) say "rule 4: NOT MET (exit $r4). CTO rule 4: not sure which changed (brain: $brain_why): $brain_rb, and/or roll back the box(es) this run changed, then verify trading resumes:" ;;
         esac
         if [ "$brain" != yes ]; then
           if [ -n "$changed_boxes" ]; then
             for h in $changed_boxes; do say "  ssh -F $C $h 'sudo goldbot-deploy --rollback <previous sha>'"; done
           else
             say "  no MT5 box was changed by this run: nothing to roll back on the boxes; read goldbot run health and the engine journals first"
           fi
         fi
         rc=1 ;;
    esac
  fi
fi
# exit: 0 deployed and rule 4 PASS; 3 rule 4 PENDING with its recheck scheduled on the brain (alerts by Telegram) and
# nothing else open; 1 anything else (a host failed or timed out, rule 4 FAIL, NOT CHECKED, PENDING not scheduled)
echo "logs: $LOG"; exit $rc
