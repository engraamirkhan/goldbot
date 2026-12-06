#!/usr/bin/env bash
# goldbot-drift-report: the MT5 box's half of health `checkout_drift:mt5:<name>` (goldbot/ops/checks/checkout_drift.py;
# prevention of incident 2026-12-01). It is the forced command of the brain's drift key in mt5's authorized_keys
# (`restrict,command="/usr/local/bin/goldbot-drift-report"`, written by goldbot-mt5-authorize-drift), so it runs as
# mt5, the owner of the box's checkout, never as root, and nothing the client sends is read: SSH_ORIGINAL_COMMAND is
# ignored, there is no argument, no pty, no forwarding.
#
# Read-only: `git --no-optional-locks` (no index refresh), the published deploy record state/deploys.jsonl read with
# a size cap. It prints exactly one line of JSON made of fixed keys, 40-hex shas, integers, one token from a fixed
# set and validated account ids (the terms key, below), so no path, file name or record text reaches the brain:
#   {"v":1,"head":"<sha|>","expected":"<sha|>","why":"<token>","changed":<n>,"head_age_s":<n>,"terms":[...]}
# why: deployed | restored (rolled_back/rollback_reverted) | failed (last record failed: unknown) | no_record |
#      no_sha | git_error. changed = tracked files modified, staged or deleted; -1 when git could not tell.
# head_age_s = seconds since .git/HEAD changed: goldbot-deploy writes HEAD at its switch and the record after its
# checks, so the brain does not judge a mismatch while HEAD is younger than its in-progress grace.
# The checkout is /opt/goldbot; GOLDBOT_DRIFT_ROOT overrides it for the tests only (sshd passes no client environment:
# PermitUserEnvironment is off by default and `restrict` changes nothing there).
set -uo pipefail
export LC_ALL=C
PATH=/usr/sbin:/usr/bin:/sbin:/bin
ROOT=${GOLDBOT_DRIFT_ROOT:-/opt/goldbot}

g() { git --no-optional-locks -c "safe.directory=$ROOT" -C "$ROOT" "$@"; }
head=$(g rev-parse HEAD 2>/dev/null | tr -cd '0-9a-f' | head -c 40)
[ ${#head} -eq 40 ] || head=""
if status=$(g status --porcelain --untracked-files=no 2>/dev/null); then
  changed=$(printf '%s' "$status" | grep -c . || true)
else
  changed=-1
fi
[[ "$changed" =~ ^-?[0-9]{1,9}$ ]] || changed=-1
age=-1
if [ -f "$ROOT/.git/HEAD" ] && [ ! -L "$ROOT/.git/HEAD" ]; then
  m=$(stat -c %Y -- "$ROOT/.git/HEAD" 2>/dev/null || stat -f %m -- "$ROOT/.git/HEAD" 2>/dev/null || echo "")
  [[ "$m" =~ ^[0-9]{1,12}$ ]] && age=$(( $(date +%s) - m ))
fi
# the running sha: goldbot-deploy's own ran_here() rule over its published record
expected_why=$(python3 -I - "$ROOT/state/deploys.jsonl" <<'PY' 2>/dev/null || echo " no_record"
import json, re, sys
SHA = re.compile(r"^[0-9a-f]{40}$")
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        text = fh.read(4 << 20)
except OSError:
    print(" no_record")
    sys.exit(0)
sha, why = "", "no_record"
for line in text.splitlines():
    try:
        r = json.loads(line)
    except ValueError:
        continue
    if not isinstance(r, dict):
        continue
    res = str(r.get("result"))
    if res in ("deployed", "deployed_degraded", "rolled_back_manual", "rolled_back", "rollback_reverted"):
        cand = str(r.get("to" if res in ("deployed", "deployed_degraded", "rolled_back_manual") else "from") or "")
        ok = bool(SHA.match(cand))
        sha = cand if ok else ""
        why = ("deployed" if res in ("deployed", "deployed_degraded", "rolled_back_manual") else "restored") \
            if ok else "no_sha"
    elif res == "failed":
        sha, why = "", "failed"
print(f"{sha} {why}")
PY
)
expected=${expected_why%% *}
why=${expected_why##* }
[[ "$expected" =~ ^[0-9a-f]{40}$ ]] || expected=""
case "$why" in deployed|restored|failed|no_record|no_sha) ;; *) why=no_record ;; esac
[ -n "$head" ] || why=git_error

# The box's MT5 terminal units for health `mt5_terminal:<account>` (incident 2026-12-06: a LiveUpdate loop showed on
# the brain only as "bridge unreachable", the bridge being down with its terminal). Same channel, same rules: read-only
# (systemctl show needs no privilege; the log status is mt5-liveupdate.sh run as mt5, which this already is), integers
# and validated account ids only, at most MAX_TERMS units. Per unit:
#   [account, state (1 active, 2 restarting or in its stop, e.g. the LiveUpdate hook's window; 0 stopped),
#    seconds up (-1 when not active), automatic restarts since its last manual start (NRestarts, -1 unknown),
#    LiveUpdate starts since the build last changed (-1 unknown), 1 when one is pending after the last start]
# The brain turns NRestarts into a count over a window itself (goldbot/ops/checks/mt5_terminal.py).
# A brain older than this ignores the key; a box older than this sends none (no mt5_terminal lines).
LU=/usr/local/libexec/goldbot/mt5-liveupdate.sh
MAX_TERMS=4
terms=""
nterms=0
units=$(systemctl list-units --all --plain --no-legend --type=service 'goldbot-mt5-terminal@*' 2>/dev/null \
        | head -c 4096 | awk '{print $1}')
for u in $units; do
  acct=${u#goldbot-mt5-terminal@}
  acct=${acct%.service}
  [[ "$acct" =~ ^[a-z0-9][a-z0-9-]{0,31}$ ]] && [ "$u" = "goldbot-mt5-terminal@$acct.service" ] || continue
  [ "$nterms" -lt "$MAX_TERMS" ] || break
  active=$(systemctl show -p ActiveState --value "$u" 2>/dev/null | head -c 32)
  sub=$(systemctl show -p SubState --value "$u" 2>/dev/null | head -c 32)
  state=0 up=-1
  if [ "$active" = active ]; then
    state=1
    since=$(systemctl show -p ActiveEnterTimestamp --value "$u" 2>/dev/null | head -c 64)
    s=$(date -d "$since" +%s 2>/dev/null || echo "")
    [[ "$s" =~ ^[0-9]{1,12}$ ]] && [ "$s" -gt 0 ] && up=$(( $(date +%s) - s ))
    [ "$up" -ge 0 ] || up=-1
  elif [ "$active" = activating ] || [ "$active" = deactivating ] || [ "$sub" = auto-restart ]; then
    state=2
  fi
  nr=$(systemctl show -p NRestarts --value "$u" 2>/dev/null | head -c 12)
  [[ "$nr" =~ ^[0-9]{1,9}$ ]] || nr=-1
  lu=-1 pend=0
  dir=$(systemctl show -p ExecStart --value "$u" 2>/dev/null | head -c 4096 \
        | grep -oE 'drive_c/MT5/[A-Za-z0-9]{1,32}/terminal64\.exe' | head -n 1 | cut -d/ -f3)
  if [ -n "$dir" ] && [ -x "$LU" ]; then
    st=$("$LU" status "$dir" 2>/dev/null | head -c 32)
    if [[ "$st" =~ ^(-?[0-9]{1,6})\ ([01]|-1)$ ]]; then
      lu=${BASH_REMATCH[1]}
      pend=${BASH_REMATCH[2]}
      [ "$pend" != -1 ] || pend=0
    fi
  fi
  terms+="${terms:+,}[\"$acct\",$state,$up,$nr,$lu,$pend]"
  nterms=$((nterms + 1))
done
printf '{"v":1,"head":"%s","expected":"%s","why":"%s","changed":%s,"head_age_s":%s,"terms":[%s]}\n' \
  "$head" "$expected" "$why" "$changed" "$age" "$terms"
