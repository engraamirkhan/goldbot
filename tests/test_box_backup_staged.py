"""scripts/mt5_box_backup_staged.sh (P9-GRACE-FALLBACK): the wine part over a staged, resumable transfer. It uses the same
tar command, excludes and checks as scripts/mt5_box_backup.sh (read from it), and the brain gets exactly the bytes
the box hashed."""
from __future__ import annotations

import hashlib
import subprocess
import tarfile
from pathlib import Path

import pytest

from tests.test_box_backup import FAKE_IONICE, _box

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "mt5_box_backup_staged.sh"

# ssh stub: box commands run locally (/home/mt5 -> $T/home); the brain's `put ... < file` copies that file to put-N.
FAKE_SSH = r"""#!/bin/sh
echo "$*" >> "$T/ssh.log"
for cmd in "$@"; do :; done
case "$cmd" in
  *"cat > "*stage.sh) cmd=$(printf '%s' "$cmd" | sed -e "s#/home/mt5#$T/home#g")
                      sed "s#/home/mt5#$T/home#g" | sh -c "$cmd"; exit $? ;;
  *"box_backup put"*) src=${cmd##*< }; cp "$src" "$T/put-$(ls "$T" | grep -c '^put-')"; echo '{"ok": true}';
                      exit "${PUT_RC:-0}" ;;
esac
cmd=$(printf '%s' "$cmd" | sed -e "s#/home/mt5#$T/home#g")
exec sh -c "$cmd"
"""
# rsync stub: copies <src> to <dst>, dropping an `alias:` prefix; fails the first FAIL_FIRST calls (a reset link)
FAKE_RSYNC = r"""#!/bin/sh
for a in "$@"; do :; done
dst=$a; src=""
for a in "$@"; do [ "$a" = "$dst" ] && break; src=$a; done
n=$(cat "$T/rsync.n" 2>/dev/null || echo 0); echo $((n+1)) > "$T/rsync.n"
if [ "$n" -lt "${FAIL_FIRST:-0}" ]; then                      # a reset mid-transfer leaves a partial destination
  head -c 100 "${src#*:}" > "${dst#*:}" 2>/dev/null; exit 12
fi
cp "${src#*:}" "${dst#*:}"
"""

# the boxes and the brain are Linux (sha256sum); the operator side hashes with its own tool
FAKE_SHA256SUM = r"""#!/bin/sh
[ -n "${SHA_EMPTY:-}" ] && exit 1
exec shasum -a 256 "$@"
"""

# flock -n <lock> <cmd...>: busy when $T/locked exists
FAKE_FLOCK = r"""#!/bin/sh
shift 2
[ -e "$T/locked" ] && exit 1
exec "$@"
"""
# the box-side tar (through sudo) exits $TAR_RC after writing when set; sha256sum prints nothing when $SHA_EMPTY is set
FAKE_SUDO_RC = r"""#!/bin/sh
while [ $# -gt 0 ]; do case "$1" in -u) shift 2 ;; -H) shift ;; *) break ;; esac; done
"$@"; r=$?
case "$*" in *tar*) [ -n "${TAR_RC:-}" ] && exit "$TAR_RC" ;; esac
exit $r
"""


def _env(tmp: Path) -> dict[str, str]:
    env = _box(tmp)
    for name, body in (("ssh", FAKE_SSH), ("rsync", FAKE_RSYNC), ("sudo", FAKE_SUDO_RC), ("ionice", FAKE_IONICE),
                       ("sha256sum", FAKE_SHA256SUM), ("flock", FAKE_FLOCK)):
        (tmp / "bin" / name).write_text(body)
        (tmp / "bin" / name).chmod(0o755)
    env.update({"GOLDBOT_STAGE_DIR": str(tmp / "stage"), "GOLDBOT_POLL_S": "0.2", "GOLDBOT_RETRY_SLEEP_S": "0"})
    return env


def _run(env: dict[str, str], *args: str, script: Path = SCRIPT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["/bin/sh", str(script), *args], capture_output=True, text=True, env=env, timeout=120)


def _names(p: Path) -> list[str]:
    with tarfile.open(p) as t:
        return t.getnames()


def test_a_staged_backup_stores_the_prefix_without_credentials_and_with_the_boxs_hash(tmp_path):
    env = _env(tmp_path)
    env["FAIL_FIRST"] = "2"                                          # the link resets twice; the retry carries on
    p = _run(env, "--force", "goldbot-mt5-icm2")
    assert p.returncode == 0, p.stdout + p.stderr
    assert "goldbot-mt5-icm2 wine:" in p.stdout and "stored" in p.stdout and "rsync retry 2" in p.stdout
    names = _names(tmp_path / "put-0")
    assert any(n.endswith("terminal64.exe") for n in names) and any(n.endswith("Config/servers.dat") for n in names)
    assert not any(n.endswith("accounts.dat") or "/bases" in n or "/logs" in n for n in names), names
    body = (tmp_path / "put-0").read_bytes()
    put = [ln for ln in (tmp_path / "ssh.log").read_text().splitlines() if "box_backup put" in ln]
    assert len(put) == 1 and f"--bytes {len(body)} --sha256 {hashlib.sha256(body).hexdigest()}" in put[0]
    assert not list((tmp_path / "work").glob("*.tar"))               # nothing left on the operator machine
    assert not list((tmp_path / "stage").glob("wine.*"))             # nor on the box


def test_a_prefix_holding_windows_credential_manager_entries_is_never_sent(tmp_path):
    env = _env(tmp_path)
    (tmp_path / "home" / ".wine" / "user.reg").write_text("[Software\\Microsoft\\Credential Manager]\n")
    p = _run(env, "--force", "goldbot-mt5-icm2")
    assert p.returncode == 1 and "credential store" in p.stdout, p.stdout
    assert not list(tmp_path.glob("put-*"))


def test_it_uses_the_single_stream_scripts_excludes(tmp_path):
    """An exclude lost from mt5_box_backup.sh reaches the staged script too, and the archive check refuses it."""
    env = _env(tmp_path)
    d = tmp_path / "scripts"
    d.mkdir()
    (d / "mt5_box_backup.sh").write_text(
        (REPO / "scripts" / "mt5_box_backup.sh").read_text().replace('--exclude="*/accounts.dat" ', ""))
    (d / "mt5_box_backup_staged.sh").write_text(SCRIPT.read_text())
    p = _run(env, "--force", "goldbot-mt5-icm2", script=d / "mt5_box_backup_staged.sh")
    assert p.returncode == 1 and "credential-like file" in p.stdout, p.stdout
    assert not list(tmp_path.glob("put-*"))


@pytest.mark.parametrize(("var", "value", "why"), [("TAR_RC", "2", "tar failed rc 2"),
                                                   ("SHA_EMPTY", "1", "staging wrote no sha256")])
def test_a_failed_tar_or_hash_on_the_box_is_never_sent_and_the_stage_is_removed(tmp_path, var, value, why):
    env = _env(tmp_path)
    env[var] = value
    p = _run(env, "--force", "goldbot-mt5-icm2")
    assert p.returncode == 1 and why in p.stdout, p.stdout
    assert not list(tmp_path.glob("put-*"))
    assert not list((tmp_path / "stage").glob("wine.*"))             # identifier-bearing stage files removed


def test_tar_exit_1_a_file_changed_while_read_is_a_warning_and_still_stored(tmp_path):
    env = _env(tmp_path)
    env["TAR_RC"] = "1"
    p = _run(env, "--force", "goldbot-mt5-icm2")
    assert p.returncode == 0 and "stored" in p.stdout, p.stdout


def test_a_stale_status_from_an_earlier_run_is_never_read(tmp_path):
    env = _env(tmp_path)
    (tmp_path / "stage").mkdir()
    (tmp_path / "stage" / "wine.st").write_text("0 " + "0" * 64 + "\n")
    (tmp_path / "stage" / "wine.tar").write_bytes(b"old")
    p = _run(env, "--force", "goldbot-mt5-icm2")
    assert p.returncode == 0 and "stored" in p.stdout, p.stdout
    assert any(n.endswith("terminal64.exe") for n in _names(tmp_path / "put-0"))


def test_a_second_job_on_the_same_box_is_refused_and_its_files_are_left_alone(tmp_path):
    env = _env(tmp_path)
    (tmp_path / "stage").mkdir()
    (tmp_path / "stage" / "wine.tar").write_bytes(b"the other job's")
    (tmp_path / "locked").touch()
    p = _run(env, "--force", "goldbot-mt5-icm2")
    assert p.returncode == 1 and "staging refused" in p.stdout, p.stdout
    assert (tmp_path / "stage" / "wine.tar").read_bytes() == b"the other job's"


@pytest.mark.parametrize("stage", ["relative/dir", "/", "/tmp/a b", "/tmp/x;rm", "/tmp/../etc"])
def test_a_stage_dir_that_is_not_a_plain_absolute_path_is_refused(tmp_path, stage):
    env = _env(tmp_path)
    env["GOLDBOT_STAGE_DIR"] = stage
    p = _run(env, "--force", "goldbot-mt5-icm2")
    assert p.returncode == 2 and "GOLDBOT_STAGE_DIR" in p.stdout
    assert not (tmp_path / "ssh.log").exists()


def test_constants_that_do_not_end_at_wine_credstore_are_refused(tmp_path):
    env = _env(tmp_path)
    d = tmp_path / "scripts"
    d.mkdir()
    (d / "mt5_box_backup.sh").write_text(
        (REPO / "scripts" / "mt5_box_backup.sh").read_text().replace("WINE_CREDSTORE=", "CREDSTORE_RENAMED="))
    (d / "mt5_box_backup_staged.sh").write_text(SCRIPT.read_text())
    p = _run(env, "--force", "goldbot-mt5-icm2", script=d / "mt5_box_backup_staged.sh")
    assert p.returncode == 2 and "constants not found" in p.stdout
    assert not (tmp_path / "ssh.log").exists()


def test_market_hours_hold_the_backup_unless_forced(tmp_path):
    env = _env(tmp_path)
    s2 = tmp_path / "s.sh"
    s2.write_text(SCRIPT.read_text().replace('dow=$(date -u +%u); hr=$(date -u +%H)', 'dow=3; hr=12'))
    (tmp_path / "mt5_box_backup.sh").write_text((REPO / "scripts" / "mt5_box_backup.sh").read_text())
    p = _run(env, "goldbot-mt5-icm2", script=s2)
    assert p.returncode == 75 and "held" in p.stdout
    assert not (tmp_path / "ssh.log").exists()


@pytest.mark.parametrize("alias", ["-oProxyCommand=touch", "10.0.0.1;x", "Box"])
def test_a_name_that_is_not_an_alias_never_reaches_ssh(tmp_path, alias):
    env = _env(tmp_path)
    p = _run(env, "--force", alias)
    assert p.returncode == 2 and "not an ssh alias" in p.stdout
    assert not (tmp_path / "ssh.log").exists()


def test_shellcheck_is_clean():
    sc = subprocess.run(["sh", "-c", "command -v shellcheck"], capture_output=True, text=True).stdout.strip()
    if not sc:
        pytest.skip("shellcheck not installed")
    r = subprocess.run([sc, "-s", "sh", str(SCRIPT)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout
