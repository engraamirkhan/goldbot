#!/usr/bin/env bash
# goldbot deploy: applies a version the OWNER chose, never one by itself (goldbot/ops/deploy.py has the flow).
# Installed root-owned at /usr/local/sbin/goldbot-deploy by the bootstrap scripts (never run from the repo, which the
# service user can write). Run every minute by goldbot-deploy.timer on the brain, or by hand on either VM:
#   sudo goldbot-deploy                          # brain: apply the owner's Telegram approval, if any
#   sudo goldbot-deploy latest                   # manual: deploy origin/main now (the MT5 box is updated only this way)
#   sudo goldbot-deploy <40-hex sha>             # manual: deploy that commit
#   sudo goldbot-deploy --rollback <40-hex sha>  # manual: go back to an OLDER commit (owner's decision)
#   sudo goldbot-deploy --stage <40-hex sha>     # brain: pre-build a commit while CI runs; touches no service (below)
# Owner flags for the manual forms:
#   --drop-unknown-local-keys  move settings.local.yaml keys the target code does not know aside (dated backup kept
#                              next to it) instead of refusing; only unknown keys, never an invalid value
#   --now                      MT5 box: restart the bridges even in market hours (a safety fix only; ADR 0094);
#                              needs --live-fault
#   --live-fault "<reason>"    the live fault this deploy fixes (printable text, at most 120 characters, recorded in
#                              deploys.jsonl): lets --now restart bridges in market hours and lets the brain restart
#                              its engines in the London and New York opens (red-team 2026-12-07 F4)
#
# Brain engines (red-team 2026-12-07 F4/A3): a forward deploy (manual or the Telegram approval) is refused Mon-Fri
# 07:00-10:00 and 12:30-15:30 UTC (ENGINE_HOLD) and Fri 20:00-22:00 UTC (ENGINE_HOLD_FRI: an engine broken by a deploy
# that close to the weekend close holds its positions over the weekend unattended; trading-safety TS1) while any engine
# unit is enabled, unless --live-fault: a manual one exits 75 with nothing changed; an approval is kept, recorded once
# as refused, and applied by the timer after the window. A rollback is never held. Only CANARY_ENGINE (icm-probe) is
# gated (trading-safety TS1 2026-12-07): it is restarted first without blocking (`systemctl restart --no-block`), and
# within ENGINE_PASS_S of that its loop heartbeat (state/heartbeat_engine-<account>.json, goldbot/ops/watchdog.py
# LoopWatch) must be started after the restart and count at least GATE_PASSES completed passes (TS4: the first runs on
# the warm start); then the other units and the other engines come back back to back. No passes in time (or the unit
# down) rolls the whole deploy back before any other engine runs the new version. The checkout is shared, so every
# engine still stops together for the switch: the stagger is on the start, which bounds a bad version to the canary
# and costs the other engines at most the canary's start (never ENGINE_PASS_S per engine). Each engine's downtime is in
# the record ("engine down per engine: <account> <s> s, ...").
# A rollback (manual, or after a failed deploy) restarts the engines without waiting for passes: recovery first.
#
# MT5 box (audit 2026-11-20, ADR 0094): a forward deploy that changes no bridge file (BRIDGE_FILES_RE, the same string
# as goldbot/ops/bridge_files.py, pinned by tests/test_bridge_files.py) restarts nothing: it moves the checkout, runs
# the target's start check as the service user (`python -m goldbot.ops.bridge_files check <accounts>`: imports, settings,
# accounts and each bridge's symbols resolve) and keeps it only when that says ok; a problem puts the old checkout back
# and refuses; a check that cannot run falls back to the full deploy below. One that does change a bridge file is
# refused Mon-Fri MARKET_FROM_H..MARKET_TO_H UTC (exit 75, nothing changed) unless --now. A rollback is never held.
# Brain: from the switch to MUTE_AFTER_S after the record, state/deploy_window.json tells health.py to hold
# tick_errors and bridge_compat alerts the deploy's own restarts cause (a real fault still alerts once it outlasts it).
#   --interrupt-jobs           deploy even while a scheduler job runs (that job's slot is not re-run); stops every
#                              goldbot-run-job@ unit first (its run is recorded as never finished)
#
# A forward deploy must be on main, a fast-forward of what runs, and must have passed CI (latest GitHub Actions runs
# of backend + frontend). A rollback must be on main, an ancestor of what runs, and must have passed CI or have run
# here before (deploys.jsonl). Before anything is touched: aux.db's schema must be one the target can open (a target
# from before schema compatibility gets aux.db stepped back 5 -> 4 with every service stopped and every row kept;
# any other unknown version is refused), settings.local.yaml must validate with the TARGET's own Settings model, on the
# brain the TARGET's load_accounts() and exploration.config_for must pass for every enabled account (check_validators), and
# no scheduler job may be mid-run (the scheduler is stopped first and checked again). After the restart every enabled
# service must be active and un-restarted for 30 s AND each service with a heartbeat (supervisor, scheduler, telegram,
# news, api) must have written a new one since its restart AND (brain) the supervisor must have
# written a new supervisor.json, else the previous commit is restored the same way. The deploy is then reported; a
# background watcher (`--watch`, own systemd unit) keeps checking for restarts until 90 s after the switch and rolls
# back the same way if one happens (a crash loop restarts every ~10 s, so 30 s of quiet plus 60 s more of watching
# catches it). A rollback itself, and the recovery after a failed deploy, wait the full 90 s. Every outcome is
# appended to deploys.jsonl. Restart order: supervisor, engines (so the trading gap is one restart), the rest.
# MT5 box: a forward deploy also waits until every bridge that ran before answers GET /health (any terminal token),
# at most BRIDGE_ANSWER_S (8 min) after the switch, and stays un-restarted STABLE_S after the last answer, else it rolls
# back (incident 2026-11-02, `bridges_answer`); the watcher's WATCH_S counts from that last answer. After a rollback
# the old version's bridges must answer too, else the record is `failed` (alerted). From the switch to the record,
# INT and TERM are ignored (review of #319, F2); run it by hand under `systemd-run --wait` (RUNBOOK 0.5).
#
# Staging (brain): `goldbot-deploy --stage <sha>` (run by scripts/release.sh right after the push, while CI runs)
# fetches the commit, makes a worktree under /opt/goldbot-stage/<sha> and pre-builds there as the service user,
# inside a memory-capped cgroup (the 1 GB brain keeps its engine): `uv sync` warms the uv cache (the real sync then
# only links files) and `npm ci && npm run build` builds web/dist when web/ differs from what runs, with a manifest
# (web source tree id, sha256 of uv.lock + pyproject.toml, sha256 of the built files). No service is touched, it is
# idempotent, and it refuses anything but a 40-hex id. The deploy reuses a stage only when the manifest's web tree
# equals the TARGET's web tree (the merge commit on main has the PR head's tree but another id) and the dist files
# hash to the manifest and are plain files only; otherwise it builds as before. Root only creates the stage folder
# (owned by the service user); everything inside is written and read as the service user.
#
# Root never writes or follows anything in a directory the service user can write: the log lives in
# /var/lib/goldbot-deploy (root only) and its copy in state/ is written BY the service user (root only pipes the
# content), so a planted symlink can only reach the service user's own files; the approval file is opened with
# O_NOFOLLOW | O_NONBLOCK, must be a regular file owned by the service user, and its content is never echoed. Every
# other read or write under /opt/goldbot (approval removal, aux.db, settings, the scheduler status, the temporary
# copy of the target's code for the settings check) runs as the service user via `sudo -u`. Root runs repo code
# never: the Python that reads repo or state data runs as the service user; root's own python3 only parses
# deploys.jsonl (root-owned) and at most 1 MiB of JSON it is piped, with -I (no cwd or environment on sys.path).
# Everything printed to root's terminal is filtered to printable ASCII (no terminal escapes from service-user output).
# git runs as the service user with GIT_NO_REPLACE_OBJECTS=1. The service user controls .git, so ancestry answers
# are trusted only as far as that account is; the installed copy of THIS script is therefore never taken from that
# git (docs/AGENT_STANDARDS.md "Root-run tooling": fetched from GitHub by root and hash-checked off-box).
#
# Optional rollback floor: /etc/goldbot/rollback-floor (root-owned, one 40-hex commit id). `--rollback` refuses any
# target that is not that commit or a descendant of it (for example, never below the auth hardening). Both the
# service user's git and GitHub's compare API (root, curl) must say so: when GitHub cannot confirm (offline, rate
# limit, an unreadable answer) the rollback is refused, and the owner removes the floor deliberately to proceed.
#
# Health baseline (brain): `goldbot run health --out` runs as the service user before the switch and again after the
# 90 s check. A check that got worse (ok < warn < fail) is reported as `deployed_degraded` with its name, on
# Telegram too; it is not rolled back automatically (exits are never gated; the owner decides).
# An engine unit that is disabled or inactive at the baseline (the S13 procedure stops it on purpose) has its
# engine-derived checks (engine, engine_loop, tick_errors for that account; reconcile stays compared, it also reports ledger mismatches) left out of the comparison: the
# baseline still read them from a heartbeat that was fresh a moment before the stop. The detail says "engine stopped
# for the deploy: <account>"; every other worsened check still yields deployed_degraded.
#
# What ran before is what runs after (incident 2026-10-20, docs/incidents/2026-10-20-deploy-rollback-left-services-stopped.md):
# the units active before the deploy are recorded first. A unit that fails to (re)start never stops the others from
# starting. A rollback restarts only those units, and after any rollback (successful or not) every one of them that is
# not active is started again; the record names what runs and what does not. An engine that was NOT active before
# (newly enabled) is started last and without waiting (--no-block), and is judged on its own: when it is down and its
# bridge is not ok (bridge:, terminal: or bridge_compat:<account> not "ok" in `goldbot run health`), the deploy is
# deployed_degraded with "engine@<account> blocked by its bridge (<check>)"; down with its bridge ok, it rolls back.
# An engine that was active before and is not after still rolls the deploy back.
set -euo pipefail
# security I1: run as root, so no command resolves through the caller's PATH (as goldbot-drift-report); children
# (sudo, systemd-run, timeout) inherit this one
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
ROOT=/opt/goldbot
REPO_API=https://api.github.com/repos/engraamirkhan/goldbot
ACTIONS_APP_ID=15368
ROLE_FILE=/etc/goldbot/role
ROLLBACK_FLOOR=/etc/goldbot/rollback-floor
VAR=/var/lib/goldbot-deploy
LOG=$VAR/deploys.jsonl
LOCK=/run/goldbot-deploy.lock
STAGE=/opt/goldbot-stage                  # owned by the service user; root never writes or reads inside it
STAGE_LOCK=/run/goldbot-stage.lock
WATCH_FILE=$VAR/watch                     # root-only: what the post-report restart watcher needs
UV=/var/lib/goldbot/.local/bin/uv
BUILD_MEM_MAX=512M                        # cgroup cap for npm/uv builds: an OOM kills the build, never the engine
STABLE_S=30                               # active + un-restarted this long (and heartbeats fresh) = healthy
WATCH_S=90                                # a restart within this long of the switch rolls back
POLL_S=2
# MT5 box: every bridge that ran before must answer GET /health (any terminal token) within this long of the switch,
# else the deploy rolls back (incident 2026-11-02: the bridge took 4 min to serve after a restart on a CPU-starved box)
BRIDGE_ANSWER_S=480
PROBE=/usr/local/sbin/goldbot-bridge-probe   # root-owned (mt5_bootstrap.sh); run as nobody, prints one token
PROBE_TIMEOUT_S=20
BRIDGE_PORT_DEFAULT=8765                  # a bridge without a watchdog drop-in naming another port (mt5-instance.sh)
BEAT_SERVICES=" supervisor scheduler telegram news api "   # = HEARTBEAT_SERVICES (tested)
# = goldbot/ops/bridge_files.py BRIDGE_FILES_RE (tests/test_bridge_files.py): a change here restarts the MT5 bridges
BRIDGE_FILES_RE='^(goldbot/__init__\.py|goldbot/(config|base|instruments)\.py|goldbot/execution/[a-z0-9_]+\.py|goldbot/ops/(__init__|run|accounts|login|login_ledger|observe|bridge_compat)\.py|goldbot/ops/services/(__init__|_base|bridge|engine)\.py|goldbot/ops/commands/(__init__|registry|services)\.py|goldbot/data/(__init__|timeutil|calendar|cme_holidays)\.py|goldbot/engine/(__init__|magic)\.py|goldbot/risk/(__init__|sizing)\.py|goldbot/labels/(__init__|triple_barrier|exit_policy)\.py|config/(settings|accounts|instruments)\.yaml|goldbot/ops/linux/mt5-bridge-requirements\.txt)$'
MARKET_FROM_H=7                           # MT5 box: bridge restarts refused Mon-Fri from 07:00 ...
MARKET_TO_H=21                            # ... to 21:00 UTC (London open to the New York close) unless --now
DEFERRED_EXIT=75                          # EX_TEMPFAIL: refused for the window, deploy again after it (or --now)
CI_TRIES=3                                # GitHub check-runs reads before CI counts as unknown (12-09: one empty
CI_RETRY_S=5                              # answer dropped an owner approval of a green commit), seconds apart
CI_BACKOFF_S=300                          # approval timer: after an unreadable answer, ask GitHub again only after
                                          # this (unauthenticated: 60 calls/h; the 12-09 403 came from a held approval
                                          # checking CI every minute for 41 min)
ENGINE_HOLD="420-600 750-930"             # brain: engine restarts refused Mon-Fri in these UTC minutes of the day
                                          # (London open 07:00-10:00, New York open 12:30-15:30) unless --live-fault
ENGINE_HOLD_FRI="1200-1320"               # ... and on Friday 20:00-22:00 UTC, before the weekend close (TS1)
CANARY_ENGINE=icm-probe                   # brain: restarted first; the least at stake (a probe account)
ENGINE_PASS_S=240                         # brain: the canary's GATE_PASSES completed passes after its restart, at most
GATE_PASSES=2                             # TS4: the first pass runs on the warm start; the second on live data
START_CHECK_S=300                         # the start check's limit (the Wine Python imports everything once)
KILL_AFTER_S=10                           # security L1: a check still running this long after its TERM is KILLed
CHECK_TMP=/tmp                            # the target-code checks' temporary copies (made as the service user)
MUTE_AFTER_S=1200                         # brain: tick_errors' 15 min memory + the 5 min alert confirmation
APPROVED=$ROOT/state/deploy/approved.json
PY_BRAIN=$ROOT/.venv/bin/python           # run only as the service user
BRIDGE_REQS=goldbot/ops/linux/mt5-bridge-requirements.txt   # MT5 box: hash-pinned from uv.lock (scripts/bridge_requirements.py)
# MT5 box: the Windows Python by absolute path (as $WINPY in mt5_bootstrap.sh), never a bare `python`: Windows runs a
# python.exe from the current directory before PATH
WINPY=/home/mt5/.wine/drive_c/users/mt5/AppData/Local/Programs/Python/Python311/python.exe
MANUAL=""
MODE=approval
DROP_KEYS=0
INTERRUPT_JOBS=0
NOW=0                                     # --now: MT5 bridge restarts allowed in market hours (safety fixes)
LIVE_FAULT=""                             # --live-fault: the reason, filtered by safe_reason
PASS_FAIL=""                              # brain: the engine that did not complete a pass after its restart
WINDOW_FROM=0                             # brain: when the alert window opened (0: no switch started)
FULL_NOTE=""                              # MT5 box: why a deploy without a bridge file still restarted them
STARTED=0
SETTLED=0
ENGINE_STOPPED=0
ENGINE_DOWN=0
ENGINE_DOWN_EACH=""                       # brain: "<account> <s> s, ..." per engine restarted by this deploy
RESTORE=0                                 # 1 while a rollback restores what ran: only units active before are started
PRE_KNOWN=0                               # 1 once the units active before the deploy are recorded
PRE_LIST=()                               # those units, in services order
declare -A PRE=()
RECOVERY=""                               # after a rollback: which of PRE_LIST run and which do not
NEW_NOTE=""                               # newly enabled engines blocked by their bridge / still starting
NEW_FAIL=""                               # a newly enabled engine down with its bridge ok
BRIDGE_NOTE=""                            # MT5 box: what each bridge answered on GET /health after the switch
BRIDGE_FAIL=""                            # MT5 box: the bridges that did not answer within BRIDGE_ANSWER_S
BRIDGE_SILENT=""                          # ... only those that never answered (not a restart)
LAST_ANSWER=0                             # MT5 box: when the last bridge answered (the watcher counts WATCH_S from it)

g() { sudo -u "$OWNER" -H env GIT_NO_REPLACE_OBJECTS=1 git -C "$ROOT" "$@"; }
as_owner() { sudo -u "$OWNER" -H "$@"; }
is_sha() { [[ "$1" =~ ^[0-9a-f]{40}$ ]]; }
enabled() { systemctl is-enabled --quiet "$1" 2>/dev/null; }
mtime() { as_owner stat -c %Y -- "$1"; }             # state/ is the service user's: never stat it as root
pypath() { if [ "$ROLE" = mt5 ]; then echo "Z:$1"; else echo "$1"; fi; }   # Wine Python sees / as Z:

publish_log() {  # copy for Telegram and the health check, written as the service user (root never touches state/)
  sudo -u "$OWNER" sh -c 'cat > "$1.tmp" && mv -f "$1.tmp" "$1"' _ "$ROOT/state/deploys.jsonl" < "$LOG" || true
}
log() {  # result from to detail -- every value is a sha, empty, fixed text written here, or a name matched by
  # [A-Za-z0-9_.<>-] (settings keys, job names), so the line is always valid JSON and never holds a value
  printf '{"ts":"%s","role":"%s","result":"%s","from":"%s","to":"%s","detail":"%s"}\n' \
    "$(date -u +%FT%TZ)" "$ROLE" "$1" "$2" "$3" "$4" >> "$LOG"
  publish_log
  [ "$WINDOW_FROM" = 0 ] || deploy_window "$MUTE_AFTER_S"    # a switch ran: hold its alerts until MUTE_AFTER_S after
  echo "$1: $4"
}
drop_approval() { [ -n "${MANUAL:-}" ] || as_owner rm -f -- "$APPROVED"; }
refuse() { log refused "$CUR" "$TARGET" "$1"; drop_approval; exit 1; }

deploy_window() {  # brain, $1 seconds: state/deploy_window.json {"from","until" epoch s} for health.py's alert hold.
  # Numbers and fixed text only, written by the service user (root only pipes it), as publish_log
  [ "$ROLE" = brain ] || return 0
  local now; now=$(date +%s)
  [ "$WINDOW_FROM" != 0 ] || WINDOW_FROM=$now
  printf '{"from":%s,"until":%s,"source":"goldbot-deploy"}\n' "$WINDOW_FROM" "$((now + $1))" \
    | sudo -u "$OWNER" sh -c 'cat > "$1.tmp" && mv -f "$1.tmp" "$1"' _ "$ROOT/state/deploy_window.json" || true
}

check_timeout() {  # [$1 limit, default START_CHECK_S] sets the caller's t=(): the target-code checks' bound. -k: a target
  # that ignores TERM is KILLed, so no check holds the deploy and its lock for ever (security L1). A timeout exits 124,
  # or 137 when the KILL was needed: see timed_out. GNU timeout KILLs its whole process group (stragglers too); the
  # uutils timeout that Ubuntu 26.04 installs as `timeout` KILLs only the direct child, so GNU's (`gnutimeout` there)
  # is preferred, and owner_run_to never lets a straggler hold the deploy through an output pipe either way.
  local tb
  t=()
  for tb in gnutimeout timeout; do
    if command -v "$tb" > /dev/null; then t=("$tb" -k "$KILL_AFTER_S" "${1:-$START_CHECK_S}"); return 0; fi
  done
}

timed_out() { [ "$1" = 124 ] || [ "$1" = 137 ]; }  # $1 exit status of a check run under check_timeout

owner_run_to() {  # $1 directory to run in, $2 output file (inside a check dir), rest: the command. As the service user,
  # stdout to the file and stderr dropped: the deploy waits for the command (bounded by check_timeout) and never for a
  # straggler that would keep a `$(...)` pipe open (CI #591: uutils' timeout KILLs only its direct child). The file is
  # opened and read only as the service user, never by root.
  as_owner bash -c 'cd -- "$1" && o=$2 && shift 2 && exec "$@" > "$o" 2> /dev/null' _ "$@"
}

owner_read() { as_owner head -c 65536 -- "$1" 2> /dev/null || true; }  # $1 owner_run_to's output file

market_hours() {  # 0 Mon-Fri MARKET_FROM_H..MARKET_TO_H UTC, from `date +%s` (1970-01-01 was a Thursday)
  local now dow hr
  now=$(date +%s); dow=$(( (now / 86400 + 4) % 7 )); hr=$(( now % 86400 / 3600 ))
  [ "$dow" -ge 1 ] && [ "$dow" -le 5 ] && [ "$hr" -ge "$MARKET_FROM_H" ] && [ "$hr" -lt "$MARKET_TO_H" ]
}

engine_session() {  # 0 Mon-Fri inside an ENGINE_HOLD window, or Friday inside ENGINE_HOLD_FRI (UTC minutes of the
  # day), from `date +%s`
  local now dow m w windows
  now=$(date +%s); dow=$(( (now / 86400 + 4) % 7 )); m=$(( now % 86400 / 60 ))
  [ "$dow" -ge 1 ] && [ "$dow" -le 5 ] || return 1
  windows=$ENGINE_HOLD; [ "$dow" != 5 ] || windows="$windows $ENGINE_HOLD_FRI"
  for w in $windows; do
    if [ "$m" -ge "${w%-*}" ] && [ "$m" -lt "${w#*-}" ]; then return 0; fi
  done
  return 1
}

safe_reason() {  # $1 the owner's or operator's --live-fault text: printable, no quotes or backslashes (it goes into
  # the JSON record and the terminal), at most 120 characters
  printf '%s' "$1" | LC_ALL=C tr -cd 'A-Za-z0-9 ._,:/+-' | cut -c1-120
}

any_engine_enabled() {
  local s
  for s in $(services); do [[ "$s" == goldbot-engine@* ]] && enabled "$s" && return 0; done
  return 1
}

engine_session_guard() {  # brain, forward deploys: no engine restart in the London or New York open without a reason
  [ "$ROLE" = brain ] && [ "$MODE" != rollback ] && [ -z "$LIVE_FAULT" ] || return 0
  engine_session && any_engine_enabled || return 0
  local why="engine restarts are held in the London and New York opens (Mon-Fri 07:00-10:00 and 12:30-15:30 UTC) and before the weekend close (Fri 20:00-22:00 UTC)"
  if [ "$MODE" = approval ]; then
    # the deploy timer runs every minute: the approval is kept and applied after the window; the hold is recorded
    # once per target (VAR is root-only), so Telegram tells the owner once
    if [ "$(cat "$VAR/held" 2> /dev/null)" != "$TARGET" ]; then
      log refused "$CUR" "$TARGET" "$why; the approval is kept and applied after the window; nothing changed"
      echo "$TARGET" > "$VAR/held"
    fi
    exit 0
  fi
  log refused "$CUR" "$TARGET" "$why; deploy again after the window, or with --live-fault <reason> for a live fault; nothing changed"
  exit "$DEFERRED_EXIT"
}

canary_first() {  # the units, CANARY_ENGINE's engine first, the others in their order
  local s c="goldbot-engine@$CANARY_ENGINE.service"
  for s in "$@"; do [ "$s" != "$c" ] || echo "$s"; done
  for s in "$@"; do [ "$s" = "$c" ] || echo "$s"; done
}

PASS_PY=$(cat <<'PY'
import json, os, stat, sys
# the engine's loop heartbeat, opened as the service user: no symlink, never blocking on a FIFO, a bounded read
try:
    fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        ok = stat.S_ISREG(os.fstat(fd).st_mode)
        d = json.loads(os.read(fd, 65536)) if ok else {}
    finally:
        os.close(fd)
    ok = ok and float(d["started"]) >= float(sys.argv[2]) - 1 and int(d.get("passes") or 0) >= int(sys.argv[3]) \
        and d.get("phase") != "starting"
except Exception:
    ok = False
print("yes" if ok else "no")
PY
)

unit_down() {  # $1 unit: 0 when it is failed, or inactive with no job queued (a `restart --no-block` still starting
  # is activating, or inactive with its start job queued: up)
  case "$(systemctl show -p ActiveState --value "$1" 2> /dev/null)" in
    active|activating|reloading|deactivating) return 1 ;;
    inactive) [ -z "$(systemctl show -p Job --value "$1" 2> /dev/null)" ] ;;
    *) return 0 ;;
  esac
}

first_pass() {  # $1 engine unit, $2 epoch taken before its restart, $3 epoch once the restart was issued: 0 once its
  # loop heartbeat was started at or after $2 and counts GATE_PASSES completed passes; 1 when the unit is down or
  # ENGINE_PASS_S passed since $3 first. Read by the service user's python3 -I; root reads one word back
  local a=${1#goldbot-engine@}; a=${a%.service}
  while :; do
    ! unit_down "$1" || return 1
    if [ "$(as_owner python3 -I -c "$PASS_PY" "$ROOT/state/heartbeat_engine-$a.json" "$2" "$GATE_PASSES" 2> /dev/null | head -c 8)" = yes ]; then
      return 0
    fi
    [ $(( $(date +%s) - $3 )) -lt "$ENGINE_PASS_S" ] || return 1
    sleep "$POLL_S"
  done
}

bridge_files_changed() {  # $1 from, $2 to: 0 when a bridge file differs or git cannot tell, 1 when none does
  local names
  names=$(g diff --name-only "$1" "$2") || return 0
  grep -qE "$BRIDGE_FILES_RE" <<< "$names"
}

bridge_start_check() {  # MT5 box, in the checkout: the target's own start check as the service user. Prints at most
  # 200 characters of [A-Za-z0-9_.:,<> -] (the record stays valid JSON and holds no value); returns its exit status
  local py=() accts=() s t=() rc=0 out
  read -r -a py <<< "$(target_py)"
  for s in $(services); do enabled "$s" || continue; s=${s#goldbot-bridge@}; accts+=("${s%.service}"); done
  [ "${#accts[@]}" -gt 0 ] || { echo "no enabled bridge"; return 4; }
  check_timeout
  check_dir_make start || { echo "no temporary directory"; return 4; }
  owner_run_to "$ROOT" "$CHECK_DIR/out" "${t[@]}" "${py[@]}" -m goldbot.ops.bridge_files check "${accts[@]}" || rc=$?
  out=$(owner_read "$CHECK_DIR/out")
  check_dir_drop
  printf '%s' "$out" | tr '\n' ' ' | tr -cd 'A-Za-z0-9_.:,<> -' | head -c 200
  return "$rc"
}

checkout_only() {  # MT5 box, no bridge file changed: move the checkout, restart nothing, once the start check says ok.
  # Exits on ok (deployed), on a problem, a timeout or a check that could not run (old checkout back, refused) and
  # when the old checkout cannot be put back (failed). Returns, with the old checkout back so the full deploy runs
  # (with its own rollback), only when the target's checkout failed or for ADR 0117's exceptions. Diffing against the
  # checkout rather than the bridge's running commit is exact: every checkout move without a bridge restart changed no bridge file, so a running bridge's files always equal
  # the checkout's (ADR 0094; the root-run probe returns one token, never the /health body with the commit).
  local out rc=0
  if ! g checkout -q --detach "$TARGET"; then   # ADR 0117: refused; the full deploy's identical checkout would run
    restore_checkout "the checkout of the target failed"   # only after every unit is stopped, and repair nothing
    refuse "no bridge file changed, but the checkout of the target failed (git status as $OWNER in $ROOT); previous checkout kept, nothing restarted"
  fi
  out=$(bridge_start_check) || rc=$?
  if [ "$rc" = 0 ]; then
    log deployed "$CUR" "$TARGET" "no bridge file changed: checkout only, bridges not restarted (start check ok)${MANUAL:+ (manual)}"
    exit 0
  fi
  timed_out "$rc" && rc=124
  case "$rc" in
    3)
      restore_checkout "the target's bridge would not start (${out:-no detail})"
      refuse "no bridge file changed, but the target's bridge would not start (${out:-no detail}); previous checkout kept, nothing restarted" ;;
    124)
      restore_checkout "the target's start check timed out after $START_CHECK_S s"
      refuse "no bridge file changed, but the target's start check timed out after $START_CHECK_S s; previous checkout kept, nothing restarted" ;;
  esac
  # ADR 0117 (amends 0094; trading-safety ruling 2026-12-01): a check that could not run (a crash, no temp dir, no
  # enabled bridge) refuses: an unchecked target never reaches a bridge restart. Only these fall through to the full
  # deploy (its own rollback, and the market-hours hold in main): a rollback (recovery), a target that changes the
  # dependencies (the running venv cannot judge it) and a target with no start check at all.
  restore_checkout "the target's start check could not run (exit $rc)"
  # Exit codes are read exactly (security L1): a git error (128) is never an exception, it refuses
  local why="" drc=0 crc=0
  if [ "$MODE" = rollback ]; then why="a rollback"   # never reached today (main: MODE=deploy only); a guard, tested
  else
    g diff --quiet "$CUR" "$TARGET" -- pyproject.toml uv.lock || drc=$?
    if [ "$drc" = 1 ]; then why="the target changes dependencies"
    elif [ "$drc" = 0 ]; then
      g cat-file -e "$TARGET:goldbot/ops/bridge_files.py" 2> /dev/null || crc=$?
      if [ "$crc" != 0 ] && g cat-file -e "$TARGET^{commit}" 2> /dev/null; then why="the target has no start check"; fi
    fi
  fi
  [ -n "$why" ] || refuse "no bridge file changed, but the target's start check could not run (exit $rc${out:+: $out}); previous checkout kept, nothing restarted"
  FULL_NOTE="start check could not run (exit $rc), full deploy: $why; "
  return 1
}

restore_checkout() {  # $1 why: put the running commit back. When even that fails: `failed`, which goldbot-deploy-all
  # reports, and exit 1. The bridges keep running, but their next start would load an unchecked tree.
  if g checkout -q --detach "$CUR" && [ "$(g rev-parse HEAD)" = "$CUR" ]; then return 0; fi
  log failed "$CUR" "$TARGET" "$1; checkout NOT restored: the bridges still run, but their next start loads an unchecked tree; nothing restarted. On the box: git status as $OWNER in $ROOT, then sudo goldbot-deploy --rollback to the running commit or fix the checkout by hand"
  drop_approval
  exit 1
}
usage() {
  echo "usage: goldbot-deploy [latest | <40-hex commit id> | --rollback <40-hex commit id> | --stage <40-hex commit id>]"
  echo "                      [--drop-unknown-local-keys] [--interrupt-jobs] [--now] [--live-fault <reason>]"
  echo "--now needs --live-fault <reason> (recorded in deploys.jsonl)"
  exit 2
}

read_approval() {  # print the approved sha, or nothing (regular file owned by the service user, no symlinks)
  python3 -I - "$APPROVED" "$OWNER" <<'PY'
import json, os, pwd, re, stat, sys
path, owner = sys.argv[1], sys.argv[2]
try:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)   # no symlink; a FIFO cannot block
except OSError:
    sys.exit(0)
st = os.fstat(fd)
if not stat.S_ISREG(st.st_mode) or st.st_uid != pwd.getpwnam(owner).pw_uid or st.st_size > 4096:
    sys.exit(0)
try:
    sha = str(json.loads(os.read(fd, 4096)).get("sha", ""))
except ValueError:
    sys.exit(0)
print(sha if re.fullmatch(r"[0-9a-f]{40}", sha) else "")
PY
}

ci_passed() {  # yes / no / unknown: the latest backend and frontend runs of $1 succeeded, or $1 is a PR merge commit on
  # main whose tree is byte-identical to its second parent (the PR head) and that head passed (the same code: release.sh
  # does not run CI a second time on main). Trees are compared by git here, never taken from the network. unknown =
  # GitHub gave no readable answer (never a pass): an approval is kept and retried, see ci_unknown.
  local own; own=$(ci_runs_passed "$1")
  if [ "$own" = yes ]; then echo yes; return; fi
  local head tree htree via
  head=$(g rev-parse -q --verify "$1^2^{commit}" 2>/dev/null) || { echo "$own"; return; }
  tree=$(g rev-parse -q --verify "$1^{tree}") && htree=$(g rev-parse -q --verify "$head^{tree}") || { echo "$own"; return; }
  is_sha "$head" && [ "$tree" = "$htree" ] || { echo "$own"; return; }
  via=$(ci_runs_passed "$head")
  if [ "$via" = yes ]; then echo yes
  elif [ "$own" = unknown ] || [ "$via" = unknown ]; then echo unknown
  else echo no; fi
}

ci_runs_passed() {  # yes / no / unknown: the latest backend and frontend GitHub Actions runs of $1 succeeded; unknown
  # when no try of CI_TRIES gets a readable check-runs answer (a network error, an empty or non-JSON body)
  is_sha "$1" || { echo no; return; }
  local i out v
  for ((i = 1; i <= CI_TRIES; i++)); do
    v=unknown
    if out=$(curl -fsS --max-time 20 -H "Accept: application/vnd.github+json" \
        "$REPO_API/commits/$1/check-runs?per_page=100&filter=latest&app_id=$ACTIONS_APP_ID" 2> /dev/null); then
      v=$(printf '%s' "$out" | python3 -I -c "
import json, sys
try:
    runs = {r['name']: r for r in json.load(sys.stdin)['check_runs']}
except Exception:
    print('unknown'); sys.exit(0)
print('yes' if all(runs.get(n, {}).get('conclusion') == 'success' for n in ('backend', 'frontend')) else 'no')") \
        || v=unknown
    fi
    case "$v" in yes|no) echo "$v"; return ;; esac
    [ "$i" -ge "$CI_TRIES" ] || sleep "$CI_RETRY_S"
  done
  echo unknown
}

ci_unknown() {  # forward deploy, CI unreadable: nothing changes; a Telegram approval is kept (the timer retries it, at
  # most every CI_BACKOFF_S: ci_backoff), recorded once per target like the window hold; a manual deploy exits
  # DEFERRED_EXIT to be run again. $VAR/ci_unknown holds "<target> <epoch s of the last ask>".
  local why="GitHub could not confirm CI on this commit (no readable answer in $CI_TRIES tries); nothing changed"
  if [ "$MODE" = approval ]; then
    local prev; prev=$(cut -d' ' -f1 "$VAR/ci_unknown" 2> /dev/null)
    [ "$prev" = "$TARGET" ] || log refused "$CUR" "$TARGET" "$why; the approval is kept and retried every few minutes"
    echo "$TARGET $(date +%s)" > "$VAR/ci_unknown"
    exit 0
  fi
  log refused "$CUR" "$TARGET" "$why; deploy again"
  exit "$DEFERRED_EXIT"
}

ci_backoff() {  # approval mode: true while this target's last unreadable answer is under CI_BACKOFF_S old (ask later)
  [ "$MODE" = approval ] || return 1
  [ -f "$VAR/ci_unknown" ] || return 1                  # no unknown yet: nothing on stderr every tick
  local t at; read -r t at < "$VAR/ci_unknown" 2> /dev/null || return 1
  [ "$t" = "$TARGET" ] && [[ "$at" =~ ^[0-9]+$ ]] && [ $(( $(date +%s) - at )) -lt "$CI_BACKOFF_S" ]
}

ci_checked() {  # yes / no / unknown for TARGET; a pass is remembered ($VAR/ci_ok, root-only), so a held approval asks
  # GitHub once, not every minute
  if [ "$(cat "$VAR/ci_ok" 2> /dev/null)" = "$TARGET" ]; then echo yes; return; fi
  local r; r=$(ci_passed "$TARGET")
  [ "$r" != yes ] || echo "$TARGET" > "$VAR/ci_ok"
  echo "$r"
}

ran_here() {  # $1 ran on this box before: the result of a deploy or an owner's rollback, or the version a failed
  # deploy restored; never a refusal (its "from" is only what ran when something was refused)
  [ -f "$LOG" ] || return 1
  python3 -I - "$LOG" "$1" <<'PY'
import json, sys
path, sha = sys.argv[1], sys.argv[2]
for line in open(path, encoding="utf-8"):
    try:
        r = json.loads(line)
    except ValueError:
        continue
    result = r.get("result")
    if (r.get("to") == sha and result in ("deployed", "deployed_degraded", "rolled_back_manual")) or \
            (r.get("from") == sha and result in ("rolled_back", "rollback_reverted")):
        sys.exit(0)
sys.exit(1)
PY
}

# ---------------------------------------------------------------- aux.db schema (BACKLOG 37; vps_update.ps1 Sync-AuxSchema)
# A commit from before the state store's step 3 knows aux.db only up to schema 4 and refuses the newer file (its
# dashboard would not start). Schema 5 only added tables, so it is stepped back to 4 with every row kept; the next
# deploy re-applies 5 without losing them. Code from step 3 on records compat_back_to and needs nothing.
aux_version() {  # aux.db schema version (empty when there is no aux.db), read as the service user
  as_owner python3 -I - "$ROOT/state/aux.db" <<'PY'
import os, sqlite3, sys
path = sys.argv[1]
if not os.path.isfile(path):
    sys.exit(0)
conn = sqlite3.connect(path, timeout=30)
has = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'").fetchone()
print((conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] or 0) if has else 0)
PY
}

aux_plan() {  # $1 target: "none", "step" (5 -> 4 with services stopped) or "refuse <version>"
  local mig v
  mig=$(g show "$1:goldbot/db/migrations.py" 2>/dev/null) || { echo none; return 0; }   # no state store yet
  if grep -q compat_back_to <<< "$mig"; then echo none; return 0; fi                    # opens newer files itself
  v=$(aux_version 2>/dev/null) || v=unreadable
  [[ "$v" =~ ^[0-9]{0,6}$ ]] || v=unreadable
  case "$v" in
    "" | [0-4]) echo none ;;
    5) echo step ;;
    *) echo "refuse $v" ;;
  esac
}

aux_step_back() {  # schema 5 -> 4, every row kept; exit 3 (nothing changed) at any other version above 4
  as_owner python3 -I - "$ROOT/state/aux.db" <<'PY'
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1], timeout=30)
have = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] or 0
if have <= 4:
    sys.exit(0)
if have != 5:
    print(f"aux.db schema version {have}: only 5 -> 4 is known, left unchanged")
    sys.exit(3)
conn.execute("DELETE FROM schema_version WHERE version = 5")
conn.execute("PRAGMA user_version = 4")
conn.commit()
print("aux.db schema 5 -> 4 for the older release (rows kept; the next deploy re-applies 5)")
PY
}

# ---------------------------------------------------------------- settings against the target (BACKLOG 39)
# Settings forbid unknown keys (goldbot/config.py _Section, extra="forbid"): a settings.local.yaml key the target code
# does not know stops every service. The tracked settings.yaml passed CI with the target's own code, so only the local
# overlay is checked: the target's goldbot/ and config/ are extracted (git archive) into a temporary directory owned by
# the service user, settings.local.yaml is copied next to its settings.yaml, and the target's own Settings model
# validates the merge. Output names keys, never values: "<unknown|invalid|unreadable> <key> <local|tracked>".
SETTINGS_PY=$(cat <<'PY'
import os, re, sys
src = sys.argv[1]
sys.path.insert(0, src)
try:
    import yaml
    from pydantic import ValidationError
    import goldbot.config as cfg
except Exception as exc:
    print(f"cannot import the target's settings model ({type(exc).__name__})")
    sys.exit(4)
real = lambda p: os.path.normcase(os.path.realpath(p))
if not real(cfg.__file__).startswith(real(src) + os.sep):
    print("cannot isolate the target's settings model")
    sys.exit(4)
SEG = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}|[0-9]{1,4}")   # a long number (an id used as a key) is masked
def name(loc):
    return ".".join(str(p) if SEG.fullmatch(str(p)) else "<key>" for p in loc) or "<settings>"
def present(d, loc):
    for p in loc:
        if isinstance(d, dict) and p in d:
            d = d[p]
        elif isinstance(d, list) and isinstance(p, int) and p < len(d):
            d = d[p]
        else:
            return False
    return True
base = os.path.join(src, "config", "settings.yaml")
try:
    with open(os.path.join(src, "config", "settings.local.yaml"), encoding="utf-8") as fh:
        local = yaml.safe_load(fh) or {}
except Exception:
    print("unreadable settings.local.yaml local")
    sys.exit(3)
merge = getattr(cfg, "settings_dict", None)          # a target without it does not read settings.local.yaml at all
try:
    cfg.Settings.model_validate(merge(base) if merge else cfg.load_yaml(base))
except ValidationError as e:
    for err in e.errors():
        loc = tuple(err.get("loc", ()))
        kind = "unknown" if err.get("type") == "extra_forbidden" else "invalid"
        print(kind, name(loc), "local" if present(local, loc) else "tracked")
    sys.exit(3)
except Exception:
    print("unreadable settings tracked")
    sys.exit(3)
PY
)

DROP_PY=$(cat <<'PY'
import datetime, os, re, sys
import yaml
path, keys = sys.argv[1], sys.argv[2:]
with open(path, encoding="utf-8") as fh:
    raw = fh.read()
data = yaml.safe_load(raw) or {}
for key in keys:
    parts = key.split(".")
    node, trail = data, []
    for p in parts[:-1]:
        q = int(p) if isinstance(node, list) and re.fullmatch(r"[0-9]+", p) else p
        if isinstance(node, dict) and q in node or isinstance(node, list) and isinstance(q, int) and q < len(node):
            trail.append((node, q))
            node = node[q]
        else:
            node = None
            break
    if isinstance(node, dict):
        node.pop(parts[-1], None)
        for parent, q in reversed(trail):                 # drop sections the removal left empty
            if parent[q] == {} and isinstance(parent, dict):
                del parent[q]
            else:
                break
stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
bak = f"{path}.{stamp}.bak"
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)                   # best effort: Linux has it; Windows (Wine) does not
fd = os.open(bak, os.O_WRONLY | os.O_CREAT | os.O_EXCL | NOFOLLOW, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as fh:
    fh.write(raw)
tmp = f"{path}.tmp"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | NOFOLLOW, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as fh:
    fh.write(yaml.safe_dump(data, sort_keys=False) if data else "")
os.replace(tmp, path)
print(os.path.basename(bak))
PY
)

# ---------------------------------------------------------------- account validators against the target (trading-safety
# LOW A1, 2026-12-01). goldbot.ops.accounts.load_accounts (cohort_clashes, shared_arm_problems, magic and broker clashes)
# and goldbot.engine.exploration.config_for (shared_rl_problems, arms with a bad row) raise on a bad config, and an
# engine that raises at its start runs none of its engine-managed exits (time barrier, Friday cut, orphan handling;
# broker SL/TP stand). So on the brain, before anything moves or restarts, the TARGET's code runs both on a temporary
# copy of its goldbot/ and config/ (git archive, owned by the service user, settings.local.yaml beside it), as the
# service user, under a timeout, with logins=False (no keyring) and no state_dir (no aux.db read or write): the engine's
# own checks short of the attach. Exit 0 ok, 3 a problem (refused, nothing changed: the running checkout and engines
# stay), anything else could not check (a target without these modules, a dependency change): noted, the 90 s check
# and its rollback decide. The MT5 boxes' twin is `bridge_files check` (checkout_only). Output: at most 300 characters
# of [A-Za-z0-9_.:,<>/ -], so the record stays valid JSON.
VALIDATORS_PY=$(cat <<'PY'
import os, sys
src = sys.argv[1]
sys.path.insert(0, src)
real = lambda p: os.path.normcase(os.path.realpath(p))
try:
    from goldbot.ops.accounts import load_accounts
    from goldbot.engine.exploration import config_for
except Exception as exc:
    print(f"cannot import the target's account validators ({type(exc).__name__})")
    sys.exit(4)
import goldbot.ops.accounts as A, goldbot.engine.exploration as E
if not all(real(m.__file__).startswith(real(src) + os.sep) for m in (A, E)):
    print("cannot isolate the target's account validators")
    sys.exit(4)
try:
    accounts = load_accounts(logins=False)
except Exception as exc:
    print(f"load_accounts: {type(exc).__name__}: {str(exc)[:240]}")
    sys.exit(3)
bad = []
for aid in sorted(accounts):
    acc = accounts[aid]
    if not getattr(acc, "enabled", False):
        continue
    try:
        config_for(acc)
    except Exception as exc:
        bad.append(f"config_for {aid}: {type(exc).__name__}: {str(exc)[:200]}")
if bad:
    print("; ".join(bad))
    sys.exit(3)
print("ok")
PY
)

CHECK_DIR=""                                  # the temporary copy a target-code check is using
CHECK_OWN_INT=0                               # 1 while check_dir_make's INT trap is set
CHECK_OWN_TERM=0                              # 1 while check_dir_make's TERM trap is set

check_dir_make() {  # $1 validators|check|start: a fresh temporary directory, made as the service user, in CHECK_DIR. Until
  # check_dir_drop an INT or TERM removes it before the deploy exits (security L2: it holds a copy of
  # settings.local.yaml). bash runs the trap once the foreground child ends, which check_timeout bounds. A RETURN trap
  # would not do: it never runs when a signal ends the shell. Each signal is tested on its own (security follow-up
  # L1): one already handled or ignored (main's F2 window, or INT ignored by a non-interactive `cmd &` parent) is left
  # as it is, and never stops the other from cleaning up.
  CHECK_DIR=$(as_owner mktemp -d "$CHECK_TMP/goldbot-deploy-$1.XXXXXX") || { CHECK_DIR=""; return 4; }
  if [ -z "$(trap -p INT)" ]; then CHECK_OWN_INT=1; trap 'check_dir_drop; exit 130' INT; fi
  if [ -z "$(trap -p TERM)" ]; then CHECK_OWN_TERM=1; trap 'check_dir_drop; exit 143' TERM; fi
}

check_dir_drop() {  # removes CHECK_DIR, as the service user, only when it has check_dir_make's exact shape: never an
  # empty, other or parent path. Resets only the traps check_dir_make set, so an ignored signal stays ignored
  if [[ "$CHECK_DIR" =~ ^"$CHECK_TMP"/goldbot-deploy-(validators|check|start)\.[A-Za-z0-9]{6}$ ]]; then
    as_owner rm -rf -- "$CHECK_DIR"
  fi
  CHECK_DIR=""
  if [ "$CHECK_OWN_INT" = 1 ]; then trap - INT; CHECK_OWN_INT=0; fi
  if [ "$CHECK_OWN_TERM" = 1 ]; then trap - TERM; CHECK_OWN_TERM=0; fi
}

validator_problems() {  # $1 target; prints at most 300 safe characters; returns 0 ok, 3 a problem, else could not check
  local localf=$ROOT/config/settings.local.yaml dir rc=0 py=() t=() out=""
  read -r -a py <<< "$(target_py)"
  check_timeout
  check_dir_make validators || return 4
  dir=$CHECK_DIR
  local paths=(goldbot config)
  g cat-file -e "$1:docs/decisions" 2>/dev/null && paths+=(docs/decisions)
  if g archive "$1" "${paths[@]}" | as_owner tar -x -C "$dir"; then
    if as_owner test -f "$localf"; then as_owner cp -- "$localf" "$dir/config/settings.local.yaml" || rc=4; fi
    if [ "$rc" = 0 ]; then
      owner_run_to "$dir" "$dir/.check-out" "${t[@]}" "${py[@]}" -I -c "$VALIDATORS_PY" "$(pypath "$dir")" || rc=$?
      out=$(owner_read "$dir/.check-out")
    fi
  else
    rc=4
  fi
  check_dir_drop
  printf '%s' "$out" | tr '\n' ' ' | tr -cd 'A-Za-z0-9_.:,<>/ -' | head -c 300
  return "$rc"
}

check_validators() {  # brain: refuse a target whose engines would refuse to start; nothing has moved or restarted yet
  local out rc=0
  out=$(validator_problems "$TARGET") || rc=$?
  timed_out "$rc" && rc=124
  case "$rc" in
    0) ;;
    3) echo "the target's account validators failed: $out"
       refuse "account validators failed with the target code (${out:-no detail}); previous checkout kept, nothing restarted" ;;
    124) refuse "account validators timed out after $START_CHECK_S s with the target code; previous checkout kept, nothing restarted" ;;
    *) echo "note: account validators not checked (${out:-exit $rc}); the 90 s check decides" ;;
  esac
}

target_py() { if [ "$ROLE" = mt5 ]; then echo "env WINEDEBUG=-all DISPLAY=:99 wine $WINPY"; else echo "$PY_BRAIN"; fi; }

settings_problems() {  # $1 target; prints problems; returns 0 valid, 3 invalid, 4 could not check
  local localf=$ROOT/config/settings.local.yaml dir rc=0 py t=()
  as_owner test -f "$localf" || return 0
  read -r -a py <<< "$(target_py)"
  check_timeout
  check_dir_make check || return 4
  dir=$CHECK_DIR
  local paths=(goldbot config)   # owner ADRs back research budget overrides above 500 (ADR 0073)
  g cat-file -e "$1:docs/decisions" 2>/dev/null && paths+=(docs/decisions)
  if g archive "$1" "${paths[@]}" | as_owner tar -x -C "$dir" \
      && as_owner cp -- "$localf" "$dir/config/settings.local.yaml"; then
    owner_run_to "$dir" "$dir/.check-out" "${t[@]}" "${py[@]}" -I -c "$SETTINGS_PY" "$(pypath "$dir")" || rc=$?
    owner_read "$dir/.check-out"
  else
    rc=4
  fi
  check_dir_drop
  return "$rc"
}

check_settings() {  # refuse (default) or, with --drop-unknown-local-keys, move unknown local keys aside
  local out rc=0 kind key where names=() keys=() droppable=1 list bak py
  out=$(settings_problems "$TARGET") || rc=$?
  [ "$rc" = 0 ] && return 0
  timed_out "$rc" && refuse "settings.local.yaml check timed out after $START_CHECK_S s with the target code; nothing changed"
  if [ "$rc" != 3 ]; then
    if g diff --quiet "$CUR" "$TARGET" -- pyproject.toml; then
      refuse "settings.local.yaml could not be checked with the target code; nothing changed"
    fi
    echo "note: settings.local.yaml not checked (this commit changes the dependencies); the 90 s check decides"
    return 0
  fi
  while read -r kind key where; do
    [ -n "$kind" ] || continue
    [[ "$key" =~ ^[A-Za-z0-9_.\<\>-]{1,200}$ ]] || key='<key>'
    names+=("$key")
    if [ "$kind" = unknown ] && [ "$where" = local ] && [[ "$key" != *'<'* ]]; then keys+=("$key"); else droppable=0; fi
  done <<< "$out"
  list=$(IFS=,; echo "${names[*]:-<settings>}")
  if [ "$DROP_KEYS" != 1 ]; then
    refuse "settings.local.yaml does not validate with the target code (keys: $list); edit it, or pass --drop-unknown-local-keys to move unknown keys aside; nothing changed"
  fi
  [ "$droppable" = 1 ] && [ "${#keys[@]}" -gt 0 ] \
    || refuse "settings problems --drop-unknown-local-keys cannot fix (keys: $list); only unknown keys in settings.local.yaml are moved; nothing changed"
  read -r -a py <<< "$(target_py)"
  bak=$(as_owner "${py[@]}" -I -c "$DROP_PY" "$(pypath "$ROOT/config/settings.local.yaml")" "${keys[@]}") \
    || refuse "could not move the unknown settings.local.yaml keys aside; nothing changed"
  [[ "$bak" =~ ^settings\.local\.yaml\.[0-9]{8}T[0-9]{6}Z\.bak$ ]] || bak="settings.local.yaml.<date>.bak"
  rc=0; settings_problems "$TARGET" > /dev/null || rc=$?
  [ "$rc" = 0 ] || refuse "settings.local.yaml still does not validate after moving keys aside (original kept as config/$bak)"
  echo "moved aside from settings.local.yaml: $list (original kept as config/$bak)"
  DROPPED="moved aside: $list, original config/$bak; "
}

# ---------------------------------------------------------------- scheduler-job guard (BACKLOG 40; vps_update.ps1 steps 3-4)
JOBS_PY=$(cat <<'PY'
import json, re, sys
from datetime import datetime
try:
    doc = json.loads(sys.stdin.read())
    jobs, locks = doc.get("jobs", {}), doc.get("locks") or {}
except (ValueError, AttributeError):
    sys.exit(0)
ok = lambda x: re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", str(x)) is not None
def later(a, b):
    try:
        return datetime.fromisoformat(str(a)) > datetime.fromisoformat(str(b))
    except (ValueError, TypeError):
        return str(a) > str(b)
running = [n for n, s in jobs.items() if isinstance(s, dict) and s.get("last_started")
           and (not s.get("last_finished") or later(s["last_started"], s["last_finished"]))]
for n in running:   # "<job> <lock key>" ("-": unknown, an older release's document)
    k = locks.get(n) if isinstance(locks, dict) else None
    print(n if ok(n) else "<job>", k if ok(n) and k is not None and ok(k) else "-")
PY
)
running_jobs() {  # scheduler jobs mid-run: aux.db through the running code, else scheduler.json (as the service user).
  # A record that says running is busy while its state/.job-<lock>.lock is held, or when it cannot be judged (no lock
  # key in the document, no lock file yet: an older release that takes no locks; no flock). Lock file there and free:
  # the scheduler died mid-job and the kernel released the lock, so the record is stale (SRE round 2): not busy, said.
  local pairs verdicts stale
  pairs=$(as_owner bash -c 'cd -- "$1" && { "$2" -m goldbot.db scheduler-status --state-dir state 2>/dev/null \
    || cat state/scheduler.json 2>/dev/null; }' _ "$ROOT" "$PY_BRAIN" | head -c 1048576 | python3 -I -c "$JOBS_PY" || true)
  [ -n "$pairs" ] || return 0
  verdicts=$(printf '%s\n' "$pairs" | as_owner bash -c 'cd -- "$1/state" 2>/dev/null && command -v flock >/dev/null \
    || { while read -r n k; do echo "busy $n"; done; exit 0; }
    while read -r n k; do
      if [ "$k" != - ] && [ -f ".job-$k.lock" ] && flock -n ".job-$k.lock" true; then echo "stale $n"; else echo "busy $n"; fi
    done' _ "$ROOT" | grep -E '^(busy|stale) [A-Za-z0-9_.<>-]{1,64}$' || true)
  stale=$(sed -n 's/^stale //p' <<< "$verdicts" | paste -sd, -)
  [ -z "$stale" ] || echo "stale run record: $stale (its lock is free: not running; the deploy goes on)" >&2
  sed -n 's/^busy //p' <<< "$verdicts" | paste -sd, -
}

running_run_jobs() {  # run-job (goldbot/ops/run_job.py) runs: an activating or active goldbot-run-job@ unit, or a
  # held state/.job-*.lock (the scheduler's own runs hold them too). The locks are tested as the service user, never
  # root (flock -n fails on a lock another process holds); without util-linux flock only the units are read.
  local units locks
  units=$(systemctl list-units --type=service --state=activating,active --no-legend --plain 'goldbot-run-job@*' \
    2>/dev/null | awk '{print $1}' | sed -e 's/^goldbot-run-job@//' -e 's/\.service$//' | paste -sd, - || true)
  locks=$(as_owner bash -c 'cd -- "$1/state" 2>/dev/null && command -v flock >/dev/null || exit 0
    for f in .job-*.lock; do [ -f "$f" ] || continue; flock -n "$f" true || echo "${f#.job-}"; done' _ "$ROOT" \
    | sed 's/\.lock$//' | grep -E '^[A-Za-z0-9_.-]{1,64}$' | paste -sd, - || true)
  echo "${units:+run-job $units}${units:+${locks:+; }}${locks:+job lock held: $locks}"
}

guard_scheduler() {  # brain: refuse while a job or a run-job runs; stop the scheduler first, then check again
  [ "$ROLE" = brain ] || return 0
  local busy; busy=$(running_run_jobs)
  if [ "$INTERRUPT_JOBS" = 1 ]; then   # nothing that imports the repo may run through the checkout; services() skips them
    if [ -n "$busy" ]; then
      echo "--interrupt-jobs: stopping $busy (its record shows it never finished; start it again after the deploy)"
      systemctl stop 'goldbot-run-job@*' || true
    fi
    return 0
  fi
  if [ -n "$busy" ]; then
    [ -n "$MANUAL" ] || exit 0                         # keep the approval; apply once the run has finished
    echo "$busy is running; deploy again after it finishes, or pass --interrupt-jobs"; exit 1
  fi
  systemctl is-active --quiet goldbot-scheduler 2>/dev/null || return 0
  local jobs; jobs=$(running_jobs)
  if [ -n "$jobs" ]; then
    [ -n "$MANUAL" ] || exit 0                         # keep the approval; apply once the job has finished
    echo "scheduler job $jobs is running; deploy again after it finishes, or pass --interrupt-jobs"; exit 1
  fi
  systemctl stop goldbot-scheduler || true
  jobs=$(running_jobs)
  busy=$(running_run_jobs)                            # a run-job started between the first look and the stop
  if [ -n "$jobs" ] || [ -n "$busy" ]; then
    systemctl start goldbot-scheduler || true
    [ -n "$MANUAL" ] || exit 0
    echo "${jobs:+scheduler job $jobs}${jobs:+${busy:+; }}$busy started while the scheduler was stopping; scheduler restarted, nothing else changed; try again later"
    exit 1
  fi
}

# ---------------------------------------------------------------- switch, check
services() {  # goldbot-run-job@ (a oneshot without [Install]: is-enabled says "static", a failed run stays loaded)
  # is never a deploy's unit: a restart would run the job again and hold the deploy until it ends (SRE HIGH-1)
  if [ "$ROLE" = mt5 ]; then
    systemctl list-units --type=service --all --no-legend --plain 'goldbot-bridge@*' | awk '{print $1}'
  else
    systemctl list-units --type=service --all --no-legend --plain 'goldbot-*' | awk '{print $1}' \
      | grep -v -e '^goldbot-deploy' -e '^goldbot-bridge-tunnel' -e '^goldbot-vnc' -e '^goldbot-run-job@' || true
  fi
}
oneshot() { [ "$(systemctl show -p Type --value "$1")" = oneshot ]; }

short() { local u=${1#goldbot-}; echo "${u%.service}"; }   # goldbot-engine@x.service -> engine@x (for the record)
pre_active() { [ "$PRE_KNOWN" != 1 ] || [ -n "${PRE[$1]:-}" ]; }   # unknown (an old watch file): every unit counts

record_pre_active() {  # the daemons active now, before anything is stopped: the set every rollback brings back
  local s
  PRE=(); PRE_LIST=()
  for s in $(services); do
    systemctl is-active --quiet "$s" 2>/dev/null || continue
    [ "$(systemctl show -p Type --value "$s")" = oneshot ] && continue   # a timer's run, not a daemon
    PRE[$s]=1; PRE_LIST+=("$s")
  done
  PRE_KNOWN=1
}

ensure_started() {  # after any rollback: start every unit that ran before the deploy and is not active; RECOVERY says
  # which run and which do not. Starts do not wait (an engine whose bridge is down would hold the others for its
  # 15 min TimeoutStartSec); they get STABLE_S to come up. Order: supervisor, engines, the rest.
  local s t0 up down
  RECOVERY=""
  [ "$PRE_KNOWN" = 1 ] && [ "${#PRE_LIST[@]}" -gt 0 ] || return 0
  for s in "${PRE_LIST[@]}"; do [[ "$s" == goldbot-supervisor* ]] || continue; systemctl is-active --quiet "$s" || systemctl start --no-block "$s" || true; done
  for s in "${PRE_LIST[@]}"; do [[ "$s" == goldbot-engine@* ]] || continue; systemctl is-active --quiet "$s" || systemctl start --no-block "$s" || true; done
  for s in "${PRE_LIST[@]}"; do
    [[ "$s" == goldbot-supervisor* || "$s" == goldbot-engine@* ]] && continue
    systemctl is-active --quiet "$s" || systemctl start --no-block "$s" || true
  done
  t0=$(date +%s)
  while :; do
    up=""; down=""
    for s in "${PRE_LIST[@]}"; do
      if systemctl is-active --quiet "$s"; then up+="${up:+,}$(short "$s")"; else down+="${down:+,}$(short "$s")"; fi
    done
    [ -n "$down" ] && [ $(( $(date +%s) - t0 )) -lt "$STABLE_S" ] || break
    sleep "$POLL_S"
  done
  RECOVERY="running: ${up:-none}; not running: ${down:-none}"
  echo "after the rollback: $RECOVERY"
}

stop_all() {  # inputs first, then the supervisor, engines and bridges last (exits run until the last moment)
  local s
  for s in "$@"; do case "$s" in goldbot-supervisor* | goldbot-engine@* | goldbot-bridge@*) ;; *) systemctl stop "$s" || return 1 ;; esac; done
  for s in "$@"; do case "$s" in goldbot-supervisor*) systemctl stop "$s" || return 1 ;; esac; done
  for s in "$@"; do case "$s" in goldbot-engine@* | goldbot-bridge@*) systemctl stop "$s" || return 1 ;; esac; done
  return 0
}

# Runs as the SERVICE USER (bash -c): hashing the built dashboard and judging a stage. Root never reads or follows
# anything in the stage folder; it only gets back a path that matches $STAGE/<40-hex> and re-checks that.
STAGE_SH='
h() { if command -v sha256sum > /dev/null; then sha256sum "$@"; else shasum -a 256 "$@"; fi; }
dist_hash() {  # sha256 over every file (name and content) in dir $1; non-zero when it holds anything but plain files
  [ -f "$1/index.html" ] && [ -z "$(find "$1" ! -type f ! -type d | head -1)" ] || return 1
  ( cd -- "$1" && find . -type f -print0 | LC_ALL=C sort -z | while IFS= read -r -d "" f; do h "$f"; done | h | cut -d" " -f1 )
}
manifest_ok() {  # $1 stage dir: finished (manifest written last) and, when it holds a dashboard, the files match it
  [ -f "$1/manifest" ] || return 1
  if grep -qx "dist=yes" "$1/manifest"; then
    local want; want=$(sed -n "s/^dist_sha256=\([0-9a-f]\{64\}\)\$/\1/p" "$1/manifest")
    [ -n "$want" ] && [ "$(dist_hash "$1/web/dist")" = "$want" ] || return 1
  fi
}
export GIT_NO_REPLACE_OBJECTS=1
'

# args: ROOT STAGE SHA UV. Fetch, worktree and prune all happen here, inside the memory-capped cgroup.
STAGE_BUILD_SH='
set -euo pipefail
root=$1; stage=$2; sha=$3; uv=$4; d=$stage/$sha
if manifest_ok "$d"; then echo "already staged: $sha"; exit 0; fi
# keep the two newest other stages (disk), drop the rest and any half-built one of this commit
for old in $(ls -1dt "$stage"/*/ 2> /dev/null | tail -n +3); do
  git -C "$root" worktree remove -f -- "$old" 2> /dev/null || rm -rf -- "$old"
done
if [ -e "$d" ]; then git -C "$root" worktree remove -f -- "$d" 2> /dev/null || rm -rf -- "$d"; fi
git -C "$root" worktree prune
git -C "$root" worktree add -q --detach "$d" "$sha"
lock=$( cd "$d" && { cat uv.lock pyproject.toml 2> /dev/null || true; } | h | cut -d" " -f1 )
blobs() { git -C "$root" rev-parse "$1:uv.lock" "$1:pyproject.toml" 2> /dev/null || echo none; }
if [ "$(blobs HEAD)" != "$(blobs "$sha")" ]; then
  # warms the uv cache (wheels downloaded, built and unpacked); the real sync then only links files. The throw-away
  # environment goes again at once: it is only here so uv has somewhere to install to.
  ( cd "$d" && UV_PROJECT_ENVIRONMENT="$d/.venv" "$uv" sync -q --frozen --extra live --python 3.11 )
  rm -rf -- "$d/.venv"
fi
webtree=$(git -C "$root" rev-parse "$sha:web" 2> /dev/null || echo none)
distflag=no; disthash=""
if [ "$webtree" != "$(git -C "$root" rev-parse HEAD:web 2> /dev/null || echo none)" ]; then
  ( cd "$d/web" && npm ci --silent && npm run build )
  rm -rf -- "$d/web/node_modules"                      # only dist is kept (disk)
  disthash=$(dist_hash "$d/web/dist"); distflag=yes
fi
{ echo "sha=$sha"; echo "web_tree=$webtree"; echo "lock_sha256=$lock"; echo "dist=$distflag"; echo "dist_sha256=$disthash"; } \
  > "$d/manifest.tmp"
mv -f -- "$d/manifest.tmp" "$d/manifest"
echo "staged $sha (web: $distflag)"
'

build_run() {  # run "$@" as the service user in a memory-capped, low-priority cgroup: an OOM kills the build only
  systemd-run --quiet --wait --collect --pipe -p MemoryMax="$BUILD_MEM_MAX" -p Nice=19 -p IOSchedulingClass=idle -- \
    sudo -u goldbot -H env NODE_OPTIONS=--max-old-space-size=384 "$@"
}

stage() {  # $1 sha: pre-build while CI runs. Touches no service and no file under /opt/goldbot except .git (fetch, worktree)
  local sha=$1
  [ "$ROLE" = brain ] || { echo "--stage is for the brain (the MT5 box has nothing to pre-build)"; exit 1; }
  is_sha "$sha" || usage
  [ ! -L "$STAGE" ] || { echo "$STAGE is a symlink: refused"; exit 1; }
  install -d -m 755 -o "$OWNER" -g "$OWNER" "$STAGE"
  exec 8> "$STAGE_LOCK"
  flock -n 8 || { echo "a stage or a deploy is already running; nothing staged (the deploy builds as before)"; exit 0; }
  g fetch -q origin "$sha" || g fetch -q origin || { echo "cannot fetch $sha from origin"; exit 1; }
  g cat-file -e "$sha^{commit}" 2> /dev/null || { echo "$sha is not a commit of this repository"; exit 1; }
  local cur; cur=$(g rev-parse HEAD)
  is_sha "$cur" && g merge-base --is-ancestor "$cur" "$sha" \
    || { echo "$sha is not a fast-forward of the running commit; nothing staged"; exit 1; }
  build_run bash -c "$STAGE_SH$STAGE_BUILD_SH" _ "$ROOT" "$STAGE" "$sha" "$UV" \
    || { echo "staging failed (nothing was touched; the deploy builds as before)"; exit 1; }
}

staged_dist() {  # $1 target: print the stage folder whose finished manifest has the target's web tree and intact files
  local d
  d=$(as_owner bash -c "$STAGE_SH"'
    want=$(git -C "$1" rev-parse --verify -q "$2:web") || exit 0
    for m in "$3"/*/manifest; do
      [ -f "$m" ] || continue
      grep -qx "web_tree=$want" "$m" && grep -qx "dist=yes" "$m" && manifest_ok "$(dirname "$m")" && { dirname "$m"; exit 0; }
    done' _ "$ROOT" "$1" "$STAGE" 2> /dev/null | head -c 200 | head -1) || true
  [[ "$d" =~ ^${STAGE}/[0-9a-f]{40}$ ]] && echo "$d"
  return 0
}

install_web() {  # $1 target: the staged dashboard when a verified stage matches, else npm ci + build as before
  local d; d=$(staged_dist "$1")
  # one as_owner per command: root never writes the service user's tree (tests/test_root_tooling_rules.py)
  if [ -n "$d" ] && as_owner rm -rf -- "$ROOT/web/dist.new" "$ROOT/web/dist.old" \
      && as_owner cp -R -- "$d/web/dist" "$ROOT/web/dist.new" \
      && { [ ! -e "$ROOT/web/dist" ] || as_owner mv -- "$ROOT/web/dist" "$ROOT/web/dist.old"; } \
      && as_owner mv -- "$ROOT/web/dist.new" "$ROOT/web/dist" \
      && as_owner rm -rf -- "$ROOT/web/dist.old"; then
    echo "dashboard: reused the verified stage $d"
    return 0
  fi
  build_run bash -c "cd $ROOT/web && npm ci --silent && npm run build"
}

install_for() {  # reinstall Python deps / rebuild the dashboard only when they changed between $1 and $2
  local changed; changed=$(g diff --name-only "$1" "$2")
  if [ "$ROLE" = brain ]; then
    if grep -qE '^(pyproject.toml|uv.lock)$' <<< "$changed"; then     # exact versions from uv.lock, as the bootstrap
      build_run bash -c "cd $ROOT && $UV sync -q --frozen --extra live --python 3.11" || return 1
    fi
    if grep -q '^web/' <<< "$changed"; then install_web "$2" || return 1; fi
  elif grep -qE "^(uv.lock|$BRIDGE_REQS)\$" <<< "$changed" && as_owner test -f "$ROOT/$BRIDGE_REQS"; then
    # MT5 box: exact versions + sha256 from uv.lock, wheels only (scripts/bridge_requirements.py). A commit from before
    # the file existed (a rollback) keeps the installed packages: older code never pinned them anyway. The bridges stop
    # first: Wine cannot replace a .pyd a running bridge has loaded (half-installed package); switch_to starts them.
    local svcs; mapfile -t svcs < <(services)
    stop_all "${svcs[@]}" || return 1
    sudo -u mt5 -H env WINEDEBUG=-all DISPLAY=:99 wine "$WINPY" -m pip install -q --require-hashes --no-deps \
      --only-binary :all: -r "Z:$ROOT/$BRIDGE_REQS" || return 1
  fi
  return 0
}

declare -A RESTARTS RESTARTED_AT
switch_to() {  # $1 from, $2 to; returns non-zero on any failure (the caller rolls back)
  local aux svcs s
  aux=$(aux_plan "$2")
  if [[ "$aux" == refuse* ]]; then echo "aux.db schema ${aux#refuse }: $2 cannot open it and no step-back is known"; return 1; fi
  mapfile -t svcs < <(services)
  # Nothing that imports the repo or the venv runs while the files change underneath it (a half-written .venv or
  # checkout under a live engine): stop every enabled unit first, inputs, then the supervisor, engines and bridges last
  # (stop_all: exits run until the last moment). With a verified stage the window to the restarts below is seconds.
  local on=()
  for s in "${svcs[@]}"; do ! enabled "$s" || on+=("$s"); done
  stop_all "${on[@]}" || return 1
  ENGINE_STOPPED=$(date +%s)
  g checkout -q --detach "$2" || return 1
  install_for "$1" "$2" || return 1
  if [ "$aux" = step ]; then                          # nothing may hold aux.db open while its version changes
    stop_all "${svcs[@]}" || return 1
    aux_step_back || return 1
  fi
  STARTED=$(date +%s)
  # Order: supervisor first (engines block entries until its heartbeat exists), then the engines (a restart stops the
  # old engine at the moment the new one starts: the trading gap is one restart, not the install), then the rest.
  # Restarts are safe: engines reconcile on start. Only enabled units: a loaded but disabled instance (a stray
  # engine) is never started by a deploy. A failed restart never stops the next one (incident 2026-10-20: one engine
  # whose bridge was not logged in left api, scheduler, telegram, news and a feed service stopped); the switch fails after
  # all were tried. An engine that was not active before the deploy is started last, without waiting, and judged on
  # its own (judge_new_engines); a rollback (RESTORE=1) starts only the units that were active before.
  local failed=0 fresh=()
  # A oneshot is stopped for the switch but never restarted: a restart runs it to its end before the next unit starts
  # (its timer starts it again).
  want() { enabled "$1" && ! oneshot "$1" && { [ "$RESTORE" != 1 ] || pre_active "$1"; }; }
  restart_one() { systemctl restart "$1" || { echo "$(short "$1") did not start"; failed=1; }; RESTARTED_AT[$1]=$(date +%s); }
  rest_units() {
    for s in "${svcs[@]}"; do
      [[ "$s" == goldbot-supervisor* || "$s" == goldbot-engine@* ]] || ! want "$s" || restart_one "$s"
    done
  }
  # red-team 2026-12-07 F4/A3, trading-safety TS1: a forward deploy on the brain gates the canary only. It is restarted
  # without blocking (the clock runs from the moment the restart is issued, not from READY), and once it completed
  # GATE_PASSES passes the other units and then the other engines come back back to back. A rollback (RESTORE, or the
  # owner's --rollback) restarts every engine back to back without a gate: recovery first.
  local engines=() gate=0 gated=0 t0 t1
  if [ "$ROLE" = brain ] && [ "$RESTORE" != 1 ] && [ "$MODE" != rollback ]; then gate=1; fi
  for s in "${svcs[@]}"; do [[ "$s" == goldbot-supervisor* ]] && want "$s" && restart_one "$s"; done
  for s in $(canary_first "${svcs[@]}"); do
    [[ "$s" == goldbot-engine@* ]] && want "$s" || continue
    if pre_active "$s"; then engines+=("$s"); else fresh+=("$s"); fi
  done
  if [ "$gate" = 1 ] && [ "${#engines[@]}" -gt 0 ] && [ "${engines[0]}" = "goldbot-engine@$CANARY_ENGINE.service" ]; then
    s=${engines[0]}; engines=("${engines[@]:1}")
    echo "engines: $(short "$s") first, the others back to back after its first passes (at most $ENGINE_PASS_S s)"
    t0=$(date +%s)
    systemctl restart --no-block "$s" || { echo "$(short "$s") did not start"; failed=1; }
    t1=$(date +%s)
    if ! first_pass "$s" "$t0" "$t1"; then
      if unit_down "$s"; then
        PASS_FAIL="$(short "$s") did not stay up after its restart (the engines after it were not started on this version)"
      else
        PASS_FAIL="$(short "$s"): no completed pass within $ENGINE_PASS_S s of its restart (the engines after it were not started on this version)"
      fi
      echo "$PASS_FAIL"
      return 1                                        # the caller rolls back and restarts every unit that ran before
    fi
    RESTARTED_AT[$s]=$(date +%s)                      # down until its passes: when it trades again
    gated=1
  fi
  # after the canary's passes the inputs come back first (the engines read them); without a canary, the engines
  # right after the supervisor as before (the trading gap is one restart)
  [ "$gated" != 1 ] || rest_units
  for s in "${engines[@]}"; do restart_one "$s"; done
  [ "$gated" = 1 ] || rest_units
  for s in "${fresh[@]}"; do
    systemctl restart --no-block "$s" || echo "$(short "$s") did not start"
    RESTARTED_AT[$s]=$(date +%s)
  done
  SETTLED=$(date +%s)
  ENGINE_DOWN=0
  ENGINE_DOWN_EACH=""
  local d
  for s in $(canary_first "${svcs[@]}"); do
    [[ "$s" == goldbot-engine@* && -n "${RESTARTED_AT[$s]:-}" ]] && pre_active "$s" || continue
    d=$((RESTARTED_AT[$s] - ENGINE_STOPPED))
    ENGINE_DOWN_EACH="${ENGINE_DOWN_EACH:+$ENGINE_DOWN_EACH, }${s#goldbot-engine@}"
    ENGINE_DOWN_EACH="${ENGINE_DOWN_EACH%.service} $d s"
    [ "$d" -le "$ENGINE_DOWN" ] || ENGINE_DOWN=$d
  done
  echo "engine down for $ENGINE_DOWN s (stopped last, started first after the switch; per engine: ${ENGINE_DOWN_EACH:-none})"
  for s in "${svcs[@]}"; do RESTARTS[$s]=$(systemctl show -p NRestarts --value "$s"); done
  return "$failed"
}

written_since() {  # $1 file, $2 epoch: the file was written by a process (re)started at or after $2, not the old one
  local t; t=$(mtime "$1" 2>/dev/null) || return 1
  [[ "$t" =~ ^[0-9]+$ ]] && [ "$t" -ge "$2" ]
}

beat_name() {  # unit -> the service name whose heartbeat_<name>.json it writes (nothing for engines, bridges, ...)
  local n=${1#goldbot-}; n=${n%.service}
  [[ "$BEAT_SERVICES" == *" $n "* ]] && echo "$n"
  return 0
}

# healthy [full]. Polls every POLL_S. Fails at once when an enabled daemon is not active or has been restarted by systemd
# since our restart. Passes when every one has been active and un-restarted for STABLE_S, every one that writes a
# heartbeat has written a new one since its restart, and (brain) the supervisor wrote a new supervisor.json. Fails when
# that is not true WATCH_S after the last restart. Engines write their heartbeat only on ticks (none at weekends), so
# for them "active and not restarted" (Type=notify: READY=1 comes after the bridge connect and model load) is the check.
# `full` (the recovery after a failed deploy, a manual rollback) waits the whole WATCH_S as the old fixed sleep did.
# Window: 30 s is three of the engine's 10 s restart cycles and 30 s of the supervisor's few-second heartbeat, so a
# service that dies on start shows before it; the 60 s left to 90 s are covered by the watcher (watch_run).
healthy() {
  local full=${1:-} now s n el ok
  while :; do
    now=$(date +%s); el=$((now - SETTLED)); ok=1
    for s in $(services); do
      enabled "$s" || continue
      # a timer-driven oneshot (e.g. goldbot-chart-fetch, every 60 s) is "static" and only briefly active: not a daemon
      [ "$(systemctl show -p Type --value "$s")" = oneshot ] && continue
      if ! pre_active "$s"; then
        [ "$RESTORE" = 1 ] && continue                # not running before: the rollback leaves it as it was
        [[ "$s" == goldbot-engine@* ]] && continue    # a newly enabled engine: judged on its own (judge_new_engines)
      fi
      systemctl is-active --quiet "$s" || return 1
      [ "$(systemctl show -p NRestarts --value "$s")" = "${RESTARTS[$s]:-0}" ] || return 1   # a crash loop restarts
      [ $((now - ${RESTARTED_AT[$s]:-$SETTLED})) -ge "$STABLE_S" ] || ok=0
      n=$(beat_name "$s")
      if [ -n "$n" ] && ! written_since "$ROOT/state/heartbeat_$n.json" "${RESTARTED_AT[$s]:-$STARTED}"; then ok=0; fi
    done
    # the supervisor writes supervisor.json every few seconds whatever the market
    if [ "$ROLE" = brain ] && enabled goldbot-supervisor; then
      written_since "$ROOT/state/supervisor.json" "${RESTARTED_AT[goldbot-supervisor.service]:-$STARTED}" || ok=0
    fi
    if [ "$full" = full ]; then
      [ "$el" -lt "$WATCH_S" ] || return $((1 - ok))
    elif [ "$ok" = 1 ]; then
      return 0
    elif [ "$el" -ge "$WATCH_S" ]; then
      return 1
    fi
    sleep "$POLL_S"
  done
}

# ---------------------------------------------------------------- MT5 box: the bridge answers (incident 2026-11-02)
# "Active and not restarted" is not "serving": on the CPU-starved probe box the bridge took 4 min after its restart to
# answer GET /health (attach, symbol selection), and the deploy had passed its window 2.5 min before that. On an MT5
# box a forward deploy therefore passes only once every bridge that ran before answers GET /health with any terminal
# token (ok, not_logged_in, ...: a login a rollback cannot restore is not a code fault and is named, not rolled back)
# within BRIDGE_ANSWER_S of the switch. No answer by then, or a stop or restart meanwhile, rolls it back. The GET runs
# as the watchdog's does: the root-owned probe as nobody (setpriv), at most 32 bytes back, [a-z_] only; the body
# never reaches root. A box without the probe (built before it) is deployed with "not checked" in the record.
bridge_port() {  # $1 bridge unit -> the port its watchdog probes (the mt5-instance.sh drop-in), else the default
  local a=${1#goldbot-bridge@} p=""
  a=${a%.service}
  if [[ "$a" =~ ^[a-z0-9][a-z0-9-]{0,31}$ ]]; then
    p=$(systemctl show -p ExecStart --value "goldbot-bridge-watchdog@$a.service" 2>/dev/null \
        | grep -oE "goldbot-bridge-watchdog $a [0-9]{1,5}( |;|\$)" | head -n 1 | awk '{print $3}') || p=""
  fi
  if [[ "$p" =~ ^[0-9]{1,5}$ ]] && [ "$p" -ge 1 ] && [ "$p" -le 65535 ]; then echo "$p"; else echo "$BRIDGE_PORT_DEFAULT"; fi
}

bridge_token() {  # $1 port: one token from the unprivileged probe (noanswer, ok, not_logged_in, ...), never the body
  setpriv --reuid=nobody --regid=nogroup --clear-groups --no-new-privs --bounding-set=-all --inh-caps=-all -- \
    env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin "$PROBE" "$1" "$PROBE_TIMEOUT_S" 2>/dev/null \
    | head -c 32 | tr -cd 'a-z_' || true
}

bridges_answer() {  # MT5 box: 0 once every bridge that ran before answers and stays up; 1 (BRIDGE_FAIL says why)
  # Review of #319, F1: every bridge's is-active and NRestarts are checked on every round, answered or not, and after
  # the last answer each must stay un-restarted STABLE_S more (LAST_ANSWER moves the watcher's deadline too).
  BRIDGE_NOTE=""; BRIDGE_FAIL=""; BRIDGE_SILENT=""; LAST_ANSWER=0
  [ "$ROLE" = mt5 ] || return 0
  if [ ! -x "$PROBE" ]; then BRIDGE_NOTE="bridge /health not checked ($PROBE missing: RUNBOOK 0.5); "; return 0; fi
  local s tok waiting
  declare -A said=() at=()
  while :; do
    waiting=""
    for s in $(services); do
      enabled "$s" && pre_active "$s" || continue
      if ! systemctl is-active --quiet "$s" || [ "$(systemctl show -p NRestarts --value "$s")" != "${RESTARTS[$s]:-0}" ]; then
        if [ -n "${said[$s]:-}" ]; then
          BRIDGE_FAIL="$(short "$s") stopped or restarted within $STABLE_S s of answering GET /health"
        else
          BRIDGE_FAIL="$(short "$s") stopped or restarted before it answered GET /health"
        fi
        return 1
      fi
      [ -z "${said[$s]:-}" ] || continue
      tok=$(bridge_token "$(bridge_port "$s")")
      if [ -n "$tok" ] && [ "$tok" != noanswer ]; then
        said[$s]=$tok; LAST_ANSWER=$(date +%s); at[$s]=$(( LAST_ANSWER - SETTLED ))
      else
        waiting+="${waiting:+, }$(short "$s")"
      fi
    done
    if [ -z "$waiting" ]; then
      [ $(( $(date +%s) - LAST_ANSWER )) -lt "$STABLE_S" ] || break      # all answered, and stable since the last
    elif [ $(( $(date +%s) - SETTLED )) -ge "$BRIDGE_ANSWER_S" ]; then
      BRIDGE_SILENT=$waiting
      BRIDGE_FAIL="$waiting did not answer GET /health within $BRIDGE_ANSWER_S s of the switch"
      return 1
    fi
    sleep "$POLL_S"
  done
  for s in "${!said[@]}"; do
    BRIDGE_NOTE+="$(short "$s") answers GET /health after ${at[$s]} s"
    [ "${said[$s]}" = ok ] || BRIDGE_NOTE+=", terminal ${said[$s]}"
    BRIDGE_NOTE+="; "
  done
  return 0
}

after_rollback_bridges() {  # MT5 box, after a rollback restored the old version: its bridges must answer too. Record
  # only (review F3: no second switch); prints why not, empty when they answer (or this is not an MT5 box)
  [ "$ROLE" = mt5 ] || return 0
  bridges_answer && return 0
  if [ -n "$BRIDGE_SILENT" ]; then
    echo "$BRIDGE_SILENT not answering GET /health after the rollback either; on an MT5 box that is usually CPU, not code (RUNBOOK 'Bridge contention on an MT5 box')"
  else
    echo "after the rollback: $BRIDGE_FAIL"
  fi
}

write_watch() {  # what the watcher needs, in the root-only folder: target, previous, deadline, then unit + restart count
  local s
  {
    local from=$SETTLED
    [ "$LAST_ANSWER" -le "$from" ] || from=$LAST_ANSWER       # review F1: WATCH_S after the last bridge answered too
    echo "$TARGET $CUR $((from + WATCH_S))"
    for s in "${!RESTARTS[@]}"; do
      enabled "$s" || continue
      [ "$(systemctl show -p Type --value "$s")" = oneshot ] && continue
      [[ "$s" == goldbot-engine@* ]] && ! pre_active "$s" && continue   # judged on its own at the deploy
      echo "$s ${RESTARTS[$s]}"
    done
    [ "$PRE_KNOWN" != 1 ] || for s in "${PRE_LIST[@]}"; do echo "pre $s"; done   # what a rollback brings back
  } > "$WATCH_FILE.tmp" && mv -f "$WATCH_FILE.tmp" "$WATCH_FILE"
}

spawn_watch() {  # its own unit: the report does not wait for it, and it outlives this run
  write_watch && systemd-run --quiet --collect --no-block --unit "goldbot-deploy-watch-$(date +%s)" \
    /usr/local/sbin/goldbot-deploy --watch || echo "note: the restart watcher could not start (the health check still watches)"
}

watch_run() {  # --watch (holds the deploy lock): until WATCH_S after the switch a restart or a stop rolls the deploy back
  local t c dl s n bad="" line
  declare -A base=()
  [ -f "$WATCH_FILE" ] || return 0
  read -r t c dl < "$WATCH_FILE" || true
  while read -r s n; do
    if [ "$s" = pre ] && [[ "$n" =~ ^goldbot-[A-Za-z0-9@._-]+$ ]]; then PRE[$n]=1; PRE_LIST+=("$n"); PRE_KNOWN=1; continue; fi
    [[ "$s" =~ ^[A-Za-z0-9@._-]+$ && "$n" =~ ^[0-9]+$ ]] && base[$s]=$n
  done < <(tail -n +2 "$WATCH_FILE")
  rm -f "$WATCH_FILE"
  { is_sha "${t:-}" && is_sha "${c:-}" && [[ "${dl:-}" =~ ^[0-9]+$ ]]; } || return 0
  [ "$(g rev-parse HEAD)" = "$t" ] || return 0        # another version was applied since: not this watcher's to judge
  TARGET=$t; CUR=$c
  while [ -z "$bad" ] && [ "$(date +%s)" -lt "$dl" ]; do
    for s in "${!base[@]}"; do
      if ! systemctl is-active --quiet "$s" || [ "$(systemctl show -p NRestarts --value "$s")" != "${base[$s]}" ]; then bad=$s; break; fi
    done
    [ -n "$bad" ] || sleep "$POLL_S"
  done
  [ -n "$bad" ] || return 0
  line="$bad restarted or stopped within ${WATCH_S} s of the switch (after the deploy was reported)"
  echo "$line; restoring $CUR"
  RESTORE=1
  deploy_window $((WATCH_S + BRIDGE_ANSWER_S + MUTE_AFTER_S))   # brain: the rollback's own restarts, as a deploy's
  local rc=0
  switch_to "$TARGET" "$CUR" && healthy full || rc=1
  ensure_started
  local silent=""
  if [ "$rc" = 0 ]; then silent=$(after_rollback_bridges); fi
  if [ -n "$silent" ]; then
    log failed "$CUR" "$TARGET" "$line; previous version restored, but ${silent}${RECOVERY:+; $RECOVERY}"
  elif [ "$rc" = 0 ]; then
    log rolled_back "$CUR" "$TARGET" "$line; previous version restored${RECOVERY:+; $RECOVERY}"
  else
    log failed "$CUR" "$TARGET" "$line; rollback did not recover every service${RECOVERY:+ ($RECOVERY)}: check journalctl -u 'goldbot-*'"
  fi
  return 1
}

floor_allows() {  # $1 target. 0: no floor, or the floor itself or a descendant of it (git AND GitHub agree);
  # 1: below the floor, or an unreadable floor; 2: GitHub cannot confirm (offline, rate limit, unreadable answer)
  [ -e "$ROLLBACK_FLOOR" ] || [ -L "$ROLLBACK_FLOOR" ] || return 0
  [ -f "$ROLLBACK_FLOOR" ] && [ ! -L "$ROLLBACK_FLOOR" ] || return 1
  local floor; floor=$(head -c 41 "$ROLLBACK_FLOOR" | tr -d '[:space:]')
  is_sha "$floor" && g merge-base --is-ancestor "$floor" "$1" 2>/dev/null || return 1
  case "$(github_descends "$floor" "$1")" in
    yes) return 0 ;;
    no) return 1 ;;
    *) return 2 ;;
  esac
}

github_descends() {  # $1 floor, $2 target: yes / no / unknown, from GitHub's compare API (root, not the service user's
  # .git, which that account can rewrite); unknown when offline or rate-limited, which refuses (floor_allows)
  curl -fsS -m 20 -H "Accept: application/vnd.github+json" "$REPO_API/compare/$1...$2?per_page=1" 2>/dev/null \
    | head -c 8388608 | python3 -I -c "
import json, sys
try:
    s = json.load(sys.stdin).get('status')
except Exception:
    s = None
print({'ahead': 'yes', 'identical': 'yes', 'behind': 'no', 'diverged': 'no'}.get(s, 'unknown'))" || echo unknown
}

# ---------------------------------------------------------------- health baseline (BACKLOG 41)
WORSE_PY=$(cat <<'PY'
import json, re, sys
RANK = {"ok": 0, "warn": 1, "fail": 2}
def load(path):
    with open(path, encoding="utf-8") as fh:
        return {str(c["name"]): RANK.get(c.get("status"), 0) for c in json.loads(fh.read(8388608))["checks"]}
before, after = load(sys.argv[1]), load(sys.argv[2])
stopped = [a for a in (sys.argv[3].split(",") if len(sys.argv) > 3 else []) if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", a)]
SKIP = {p + ":" + a for a in stopped for p in ("engine", "engine_loop", "tick_errors")}
# `deploy` reads the previous deploy record: after a degraded deploy it warns about that one, so every later deploy
# would be degraded too (self-perpetuating). It is no signal about this deploy.
worse = sorted(n for n, r in after.items() if r > before.get(n, 0) and n != "deploy")
skipped = [n for n in worse if n in SKIP]
worse = [n for n in worse if n not in SKIP]
print(",".join(n if re.fullmatch(r"[A-Za-z0-9_.:@-]{1,64}", n) else "<check>" for n in worse))
if skipped:
    print("engine stopped for the deploy: " + ",".join(sorted({n.split(":", 1)[1] for n in skipped})))
PY
)
HEALTH_BEFORE=logs/health_before_deploy.json
HEALTH_AFTER=logs/health_after_deploy.json

health_out() {  # $1 file under $ROOT: `goldbot run health --out`, as the service user, with the code that runs now
  local t=(); check_timeout 180                        # output to a file and /dev/null: no pipe a straggler can hold
  as_owner bash -c 'cd -- "$1" && mkdir -p logs && rm -f -- "$3" && "${@:4}" "$2" -m goldbot.ops.run health --out "$3" > /dev/null 2>&1; test -s "$3"' \
    _ "$ROOT" "$PY_BRAIN" "$1" "${t[@]}"
}

ENGINES_PY=$(cat <<'PY'
import json, re, sys
with open(sys.argv[1], encoding="utf-8") as fh:
    names = [str(c["name"]) for c in json.loads(fh.read(8388608))["checks"]]
print(" ".join(sorted({n.split(":", 1)[1] for n in names if n.startswith("engine_loop:") and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", n.split(":", 1)[1])})))
PY
)
STOPPED=""
stopped_engines() {  # accounts whose engine unit is disabled or inactive now (comma list); called at the baseline
  local a out=""
  for a in $(as_owner bash -c 'cd -- "$1" && python3 -I -c "$2" "$3"' _ "$ROOT" "$ENGINES_PY" "$HEALTH_BEFORE" 2>/dev/null | head -c 2000); do
    [[ "$a" =~ ^[A-Za-z0-9_.-]{1,64}$ ]] || continue
    if ! enabled "goldbot-engine@$a.service" || ! systemctl is-active --quiet "goldbot-engine@$a.service"; then out+="${out:+,}$a"; fi
  done
  echo "$out"
}

health_worse() {  # names of checks worse after than before ("" when none or when either report is missing); a second
  local out       # line "engine stopped for the deploy: <accounts>" when stopped engines hid a worsened check
  out=$(as_owner bash -c 'cd -- "$1" && python3 -I -c "$2" "$3" "$4" "$5"' _ "$ROOT" "$WORSE_PY" "$HEALTH_BEFORE" "$HEALTH_AFTER" "$STOPPED" \
    2>/dev/null | head -c 2000) || return 0
  [[ "$out" =~ ^[A-Za-z0-9_.:@,\<\>\ $'\n'-]*$ ]] && echo "$out"
}

BRIDGE_PY=$(cat <<'PY'
import json, re, sys
with open(sys.argv[1], encoding="utf-8") as fh:
    checks = {str(c["name"]): c.get("status") for c in json.loads(fh.read(8388608))["checks"]}
for a in sys.argv[2:]:
    bad = [p + ":" + a for p in ("bridge", "terminal", "bridge_compat") if checks.get(p + ":" + a, "ok") != "ok"]
    if bad and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", a):
        print(a, ",".join(bad))
PY
)

judge_new_engines() {  # after the window: each engine that was not active before the deploy, on its own. Active (or
  # still starting, no restart): fine, noted. Down with its bridge not ok: noted as blocked by its bridge, no rollback.
  # Down with its bridge ok (or health unreadable): returns 1 with NEW_FAIL, and the deploy rolls back.
  local s a st r down=() starting="" blocked="" bad="" n
  declare -A why=()
  NEW_NOTE=""; NEW_FAIL=""
  [ "$PRE_KNOWN" = 1 ] || return 0
  for s in $(services); do
    [[ "$s" == goldbot-engine@* ]] && enabled "$s" && ! pre_active "$s" || continue
    a=${s#goldbot-engine@}; a=${a%.service}
    [[ "$a" =~ ^[A-Za-z0-9_.-]{1,64}$ ]] || a='<account>'
    st=$(systemctl show -p ActiveState --value "$s"); r=$(systemctl show -p NRestarts --value "$s")
    if [ "$r" = "${RESTARTS[$s]:-0}" ] && [ "$st" = active ]; then continue; fi
    if [ "$r" = "${RESTARTS[$s]:-0}" ] && [ "$st" = activating ]; then starting+="${starting:+,}engine@$a"; continue; fi
    down+=("$a")
  done
  if [ "${#down[@]}" -gt 0 ] && health_out "$HEALTH_AFTER"; then
    while read -r a n; do
      [[ "$a" =~ ^[A-Za-z0-9_.-]{1,64}$ && "$n" =~ ^[A-Za-z0-9_.:,-]{1,250}$ ]] && why[$a]=$n
    done < <(as_owner bash -c 'cd -- "$1" && python3 -I -c "$2" "$3" "${@:4}"' _ "$ROOT" "$BRIDGE_PY" "$HEALTH_AFTER" "${down[@]}" 2>/dev/null | head -c 4000)
  fi
  for a in "${down[@]}"; do
    if [ -n "${why[$a]:-}" ]; then blocked+="${blocked:+, }engine@$a blocked by its bridge (${why[$a]})"; else bad+="${bad:+,}engine@$a"; fi
  done
  NEW_NOTE="${blocked:+$blocked; }${starting:+newly enabled $starting still starting; }"
  [ -z "$NEW_NOTE" ] || echo "${NEW_NOTE%; }"
  if [ -n "$bad" ]; then
    NEW_FAIL="newly enabled $bad did not start and its bridge is ok (or health could not tell)"
    echo "$NEW_FAIL"
    return 1
  fi
  return 0
}

main() {
  [ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
  # A dropped SSH session (SIGHUP) or a dead output filter (SIGPIPE) must never stop a deploy half-way (services
  # stopped, aux.db stepped back): both are ignored from here on, children inherit that, and when the filter dies
  # (its terminal is gone) `cat` keeps draining the pipe so no write fails. deploys.jsonl is the authoritative
  # record; the tail of the terminal output can be lost.
  trap '' PIPE HUP
  exec > >(LC_ALL=C tr -cd '[:print:]\n\t'; cat > /dev/null) 2>&1   # no terminal escapes reach root's terminal
  ROLE=$(cat "$ROLE_FILE" 2>/dev/null || echo brain)
  if [ "$ROLE" = mt5 ]; then OWNER=mt5; else OWNER=goldbot; fi
  TARGET=""
  DROPPED=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --rollback) [ $# -ge 2 ] && [ "$MODE" = approval ] || usage; MODE=rollback; TARGET=$2; shift ;;
      --drop-unknown-local-keys) DROP_KEYS=1 ;;
      --interrupt-jobs) INTERRUPT_JOBS=1 ;;
      --now) NOW=1 ;;
      --live-fault) [ $# -ge 2 ] || usage; LIVE_FAULT=$(safe_reason "$2"); [ -n "$LIVE_FAULT" ] || usage; shift ;;
      --stage) [ $# -ge 2 ] && [ "$MODE" = approval ] || usage; MODE=stage; TARGET=$2; shift ;;
      --watch) [ $# -eq 1 ] || usage; MODE=watch ;;
      -*) usage ;;
      *) [ "$MODE" = approval ] || usage; MODE=deploy; TARGET=$1 ;;
    esac
    shift
  done
  if [ "$MODE" = approval ] && { [ "$DROP_KEYS" = 1 ] || [ "$INTERRUPT_JOBS" = 1 ] || [ "$NOW" = 1 ] || [ -n "$LIVE_FAULT" ]; }; then usage; fi
  if [ "$NOW" = 1 ] && [ -z "$LIVE_FAULT" ]; then usage; fi   # red-team 2026-12-07 F4: every --now names its fault
  [ "$MODE" = approval ] || MANUAL=1
  if [ "$MODE" = stage ]; then stage "$TARGET"; exit 0; fi

  install -d -m 700 -o root -g root "$VAR"
  exec 9>"$LOCK"
  if [ "$MODE" = watch ]; then               # started by spawn_watch after the report: wait for the deploy to let go
    flock -w 30 9 || exit 0
    set +e
    trap '' INT TERM                                   # review F2, as the deploy itself
    watch_run
    exit $?
  fi
  if ! flock -n 9; then [ -n "$MANUAL" ] && echo "another deploy is running; try again in a minute"; exit 0; fi
  # a stage build still running (it started while CI ran) is waited for, then reused; the wait is bounded
  exec 8> "$STAGE_LOCK"
  flock -w 240 8 || echo "note: a stage build is still running after 240 s; building here as before"

  if [ -n "$MANUAL" ]; then
    g fetch -q origin main
    if [ "$TARGET" = latest ] && [ "$MODE" = deploy ]; then TARGET=$(g rev-parse origin/main); fi
    is_sha "$TARGET" || usage
  elif [ "$ROLE" = brain ]; then
    as_owner test -e "$APPROVED" || exit 0
    TARGET=$(read_approval)
    CUR=""
    if [ -z "$TARGET" ]; then log refused "" "" "invalid approval file (ignored)"; drop_approval; exit 1; fi
  else
    exit 0                                            # the MT5 box is updated by hand only
  fi

  g fetch -q origin main
  CUR=$(g rev-parse HEAD)
  is_sha "$CUR" || { CUR=""; refuse "the running commit could not be read as a commit id; nothing changed"; }
  if [ "$CUR" = "$TARGET" ]; then drop_approval; [ -n "$MANUAL" ] && echo "already running $TARGET"; exit 0; fi
  g merge-base --is-ancestor "$TARGET" origin/main || refuse "commit is not on main"
  if [ "$MODE" = rollback ]; then
    g merge-base --is-ancestor "$TARGET" "$CUR" \
      || refuse "a rollback goes only to an older commit of the running one (for a newer one: goldbot-deploy <sha>)"
    local frc=0; floor_allows "$TARGET" || frc=$?
    case "$frc" in
      0) ;;
      2) refuse "GitHub can't confirm the floor; remove $ROLLBACK_FLOOR deliberately to proceed" ;;
      *) refuse "target is below the rollback floor ($ROLLBACK_FLOOR), or the floor is not a known commit id" ;;
    esac
    if [ "$(ci_passed "$TARGET")" != yes ] && ! ran_here "$TARGET"; then
      refuse "rollback target neither passed CI nor ran here before"
    fi
  else
    g merge-base --is-ancestor "$CUR" "$TARGET" \
      || refuse "not a fast-forward of the running commit (to go back: goldbot-deploy --rollback <sha>)"
    ! ci_backoff || exit 0                            # approval kept; GitHub is asked again after the backoff
    case "$(ci_checked)" in
      yes) ;;
      unknown) ci_unknown ;;
      *) refuse "CI has not passed on this commit" ;;
    esac
  fi

  if [ "$ROLE" = brain ] && as_owner sh -c 'ls -- "$1"/*.json' _ "$ROOT/state/approvals/pending" > /dev/null 2>&1; then
    [ -n "$MANUAL" ] && { echo "an entry awaits your approval; deploy again after it is decided"; exit 1; }
    exit 0                                            # keep the approval; apply once the entry is decided
  fi
  engine_session_guard                                # red-team 2026-12-07 F4: exits in the opens without a reason

  local aux; aux=$(aux_plan "$TARGET")
  [[ "$aux" != refuse* ]] \
    || refuse "aux.db is at schema ${aux#refuse }, which the target cannot open and no step-back is known; nothing changed"
  check_settings
  if [ "$ROLE" = brain ]; then check_validators; fi   # trading-safety LOW A1: before anything moves or restarts
  if [ "$ROLE" = mt5 ] && [ "$MODE" = deploy ]; then   # ADR 0094: a rollback is recovery and is never held back
    bridge_files_changed "$CUR" "$TARGET" || checkout_only || true   # exits unless the full deploy must run after all
    if market_hours && [ "$NOW" != 1 ]; then
      log refused "$CUR" "$TARGET" "${FULL_NOTE}bridge files changed: bridge restarts are held in market hours (Mon-Fri $MARKET_FROM_H:00-$MARKET_TO_H:00 UTC); deploy again after $MARKET_TO_H:00 UTC, or with --now for a safety fix; nothing changed"
      exit "$DEFERRED_EXIT"
    fi
  fi
  if [ "$ROLE" = mt5 ]; then   # a forward deploy and a manual --rollback alike
    # ADR 0117 hardening: the switch's checkout must not fail after every bridge is stopped: the target commit is
    # here and no tracked file is changed (staged or not); refused while every unit still runs
    if ! g cat-file -e "$TARGET^{commit}" 2> /dev/null; then
      refuse "${FULL_NOTE}the target commit is not in the checkout's object store; nothing stopped"
    fi
    if ! g diff --quiet HEAD || ! g diff --cached --quiet; then
      refuse "${FULL_NOTE}the checkout has tracked changes (git status as $OWNER in $ROOT); nothing stopped"
    fi
    # security I2: an untracked file at a path the target tracks (or a file where it has a directory) also fails the
    # checkout after stop_all. A dry run of checkout's own two-way merge, as the service user, writes no file; the
    # refresh first (index stat data only, as `git status` does) keeps a touched but unchanged file from refusing.
    # git's words only pick the fixed text below; they are never logged
    local rt_err
    g update-index -q --refresh > /dev/null 2>&1 || true
    if ! rt_err=$(g read-tree -m -u -n HEAD "$TARGET" 2>&1 > /dev/null); then
      if [[ "$rt_err" == *"Untracked working tree file"* ]]; then
        refuse "${FULL_NOTE}an untracked file would be overwritten by the target (git status as $OWNER in $ROOT); nothing stopped"
      fi
      refuse "${FULL_NOTE}a dry run of the checkout of the target failed (git status as $OWNER in $ROOT); nothing stopped"
    fi
  fi
  # security I1: the --now note only once the pre-stop check passed (a refusal there restarted nothing)
  if [ "$ROLE" = mt5 ] && [ "$MODE" = deploy ] && [ "$NOW" = 1 ] && market_hours; then
    FULL_NOTE+="bridges restarted in market hours (--now, live fault: $LIVE_FAULT); "
  elif [ "$ROLE" = brain ] && [ -n "$LIVE_FAULT" ] && engine_session; then
    FULL_NOTE+="engines restarted in the London or New York open (live fault: $LIVE_FAULT); "
  elif [ -n "$LIVE_FAULT" ]; then
    FULL_NOTE+="live fault: $LIVE_FAULT; "
  fi
  BASELINE=0
  if [ "$ROLE" = brain ]; then
    if health_out "$HEALTH_BEFORE"; then BASELINE=1; STOPPED=$(stopped_engines); else echo "note: no health baseline (health did not run); no comparison after the deploy"; fi
  fi
  record_pre_active                                   # before guard_scheduler stops the scheduler
  guard_scheduler
  if [ "$MODE" = rollback ] && as_owner test -e "$APPROVED"; then   # a newer approved version must not follow
    as_owner rm -f -- "$APPROVED"
    echo "a pending Telegram deploy approval was cancelled by this rollback"
  fi

  set +e                                              # from here every failure leads to a rollback, never an abort
  # review F2: a Ctrl-C or a TERM from here on would leave the services stopped or the switch half done: ignored until
  # the outcome is logged (the process exits right after it). Run it under systemd-run --wait (RUNBOOK 0.5).
  trap '' INT TERM
  deploy_window $((WATCH_S + BRIDGE_ANSWER_S + MUTE_AFTER_S))   # brain: until the record moves it to MUTE_AFTER_S after
  local full=""; [ "$MODE" = deploy ] || full=full     # a manual rollback waits the whole 90 s; a forward deploy does not
  switch_to "$CUR" "$TARGET" && healthy $full
  local ok=$?
  if [ "$ok" = 0 ]; then judge_new_engines || ok=1; fi
  if [ "$ok" = 0 ] && [ "$MODE" = deploy ]; then
    bridges_answer || ok=1                            # MT5 box: serving, not only active (incident 2026-11-02)
  elif [ "$ok" = 0 ]; then                            # the owner's rollback: said, never reverted for it
    bridges_answer || BRIDGE_NOTE="${BRIDGE_FAIL}; "
  fi
  local took=$(( $(date +%s) - STARTED ))
  drop_approval
  if [ "$ok" = 0 ]; then
    local worse="" note="" raw=""
    if [ "$BASELINE" = 1 ]; then
      health_out "$HEALTH_AFTER" && raw=$(health_worse)
      worse=${raw%%$'\n'*}
      # an engine's stale-bars / entries-blocked warn right after its restart clears within about a minute (it needs
      # the next decision bar): re-check up to 3 times, 25 s apart; only a worsening that persists is reported

      for _ in 1 2 3; do
        [[ ",$worse," == *,engine:* ]] || break
        sleep 25
        health_out "$HEALTH_AFTER" && raw=$(health_worse)
        worse=${raw%%$'\n'*}
      done
      [ "$raw" = "$worse" ] || note="${raw#*$'\n'}; "
    fi
    note="${FULL_NOTE}${NEW_NOTE}${BRIDGE_NOTE}${note}"
    if [ "$MODE" = rollback ]; then
      log rolled_back_manual "$CUR" "$TARGET" "${DROPPED}${note}${worse:+degraded: $worse; }older version restored on the owner's request; all services stable for 90 s"
    elif [ -n "$worse" ] || [[ "$NEW_NOTE" == *"blocked by its bridge"* ]]; then
      log deployed_degraded "$CUR" "$TARGET" "${DROPPED}${note}deployed (degraded: ${worse:-an engine blocked by its bridge}); all services stable with fresh heartbeats after ${took} s (engine down ${ENGINE_DOWN} s; engine down per engine: ${ENGINE_DOWN_EACH:-none})${MANUAL:+ (manual)}; not rolled back: goldbot run health"
    else
      log deployed "$CUR" "$TARGET" "${DROPPED}${note}all services stable with fresh heartbeats after ${took} s (engine down ${ENGINE_DOWN} s; engine down per engine: ${ENGINE_DOWN_EACH:-none})${MANUAL:+ (manual)}"
    fi
    [ "$MODE" = deploy ] && spawn_watch
    exit 0
  fi
  RESTORE=1                                           # bring back exactly what ran before the deploy
  local back=0
  switch_to "$TARGET" "$CUR" && healthy full || back=1
  ensure_started                                      # whatever happened above: nothing that ran before stays stopped
  local why="${DROPPED}${PASS_FAIL:+$PASS_FAIL; }${NEW_FAIL:+$NEW_FAIL; }${BRIDGE_FAIL:+$BRIDGE_FAIL; }" rec="${RECOVERY:+; $RECOVERY}" silent=""
  if [ "$back" = 0 ]; then silent=$(after_rollback_bridges); fi
  if [ -n "$silent" ]; then
    log failed "$CUR" "$TARGET" "${why}previous version restored, but ${silent}${rec}"
    exit 1
  fi
  if [ "$back" = 0 ]; then
    if [ "$MODE" = rollback ]; then
      log rollback_reverted "$CUR" "$TARGET" "${why}the rollback failed or a service was unstable; the version that ran before is restored$rec"
    else
      log rolled_back "$CUR" "$TARGET" "${why}the update failed or a service was unstable; previous version restored$rec"
    fi
  else
    log failed "$CUR" "$TARGET" "${why}rollback did not recover every service${RECOVERY:+ ($RECOVERY)}: check journalctl -u 'goldbot-*'"
  fi
  exit 1
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; fi
