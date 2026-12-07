"""MT5 box backup (P9-grace-fallback, RUNBOOK "Bridge host reclaimed"): goldbot/ops/box_backup.py on the brain and
scripts/mt5_box_backup.sh on the operator machine. Credentials never reach the stream, a truncated stream never becomes
a snapshot, and the box is never loaded in market hours without --force."""
from __future__ import annotations

import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from goldbot.ops import box_backup as bb
from goldbot.ops.backup import BackupError, Restic

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "mt5_box_backup.sh"


# ---------------------------------------------------------------- brain side
def test_put_args_store_under_the_boxs_own_host_and_tag_so_the_brains_retention_never_touches_them():
    a = bb.put_args("goldbot-mt5-probe2", "wine")
    assert a[:4] == ["backup", "--json", "--stdin", "--stdin-filename"]
    assert "goldbot-mt5-probe2-wine.tar.gz" in a
    assert a[a.index("--host") + 1] == "mt5-box-goldbot-mt5-probe2"
    assert "mt5-box" in a and "goldbot" not in a[a.index("--host"):] or a.count("goldbot") == 0


@pytest.mark.parametrize(("box", "part"), [("10.0.0.1", "wine"), ("a b", "wine"), ("box;rm", "wine"),
                                           ("Box", "wine"), ("x" * 41, "wine"), ("goldbot-mt5-icm2", "keys")])
def test_a_box_that_is_not_an_alias_or_an_unknown_part_is_refused(box, part):
    with pytest.raises(BackupError):
        bb.put_args(box, part)


def test_dump_args_take_latest_or_a_snapshot_id_only():
    assert bb.dump_args("goldbot-mt5-icm2", "system")[-2:] == ["latest", "/goldbot-mt5-icm2-system.tar.gz"]
    with pytest.raises(BackupError):
        bb.dump_args("goldbot-mt5-icm2", "system", "latest; rm")


class _Runner:
    def __init__(self, rc: int = 0, out: str = "") -> None:
        self.rc, self.out, self.calls = rc, out, []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        assert "input" not in kw and "stdin" not in kw          # the stream is the inherited stdin
        return subprocess.CompletedProcess(argv, self.rc, self.out, "boom secret-value")


def _restic(runner: _Runner) -> Restic:
    return Restic({"RESTIC_PASSWORD": "secret-value"}, host="goldbot-brain", runner=runner)


def test_put_records_the_snapshot(tmp_path):
    out = "\n".join([json.dumps({"message_type": "status"}),
                     json.dumps({"message_type": "summary", "snapshot_id": "abc123"})])
    r = _Runner(out=out)
    rec = bb.put(_restic(r), tmp_path / "work", tmp_path, "goldbot-mt5-icm2", "wine", clock=lambda: 5.0)
    assert rec == {"ts": 5.0, "ok": True, "snapshot_id": "abc123", "error": None}
    assert r.calls[0][1:] == bb.put_args("goldbot-mt5-icm2", "wine")
    doc = json.loads((tmp_path / bb.LAST_FILE).read_text())
    assert doc["goldbot-mt5-icm2"]["wine"]["snapshot_id"] == "abc123"


def test_a_failed_put_is_recorded_without_the_secret(tmp_path):
    with pytest.raises(BackupError):
        bb.put(_restic(_Runner(rc=1)), tmp_path / "work", tmp_path, "goldbot-mt5-icm2", "system")
    rec = json.loads((tmp_path / bb.LAST_FILE).read_text())["goldbot-mt5-icm2"]["system"]
    assert rec["ok"] is False and "secret-value" not in rec["error"] and "***" in rec["error"]


# ---------------------------------------------------------------- operator side
# ssh stub: the box's command runs against $T/home (for /home/mt5) or $T/root (for /), as the box would; the brain's
# `put` saves its stdin. sudo and ionice are pass-through stubs.
FAKE_SSH = r"""#!/bin/sh
echo "$*" >> "$T/ssh.log"
host=""; skip=0
for a in "$@"; do
  if [ $skip = 1 ]; then skip=0; continue; fi
  case "$a" in -F|-o) skip=1 ;; -*) ;; *) host=$a; break ;; esac
done
for cmd in "$@"; do :; done
case "$cmd" in
  *box_backup*) cat > "$T/put-$(ls "$T" | grep -c '^put-')"; echo '{"ok": true}'; exit "${PUT_RC:-0}" ;;
esac
[ -f "$T/truncate" ] && { printf '\037\213\010partial'; exit 0; }
cmd=$(printf '%s' "$cmd" | sed -e "s#/home/mt5#$T/home#g" -e "s#cd / #cd $T/root #")
exec sh -c "$cmd"
"""
FAKE_SUDO = """#!/bin/sh
while [ $# -gt 0 ]; do case "$1" in -u) shift 2 ;; -H) shift ;; *) break ;; esac; done
exec "$@"
"""
FAKE_IONICE = """#!/bin/sh
shift
exec "$@"
"""


def _box(tmp: Path) -> dict[str, str]:
    (tmp / "bin").mkdir()
    for name, body in (("ssh", FAKE_SSH), ("sudo", FAKE_SUDO), ("ionice", FAKE_IONICE)):
        (tmp / "bin" / name).write_text(body)
        (tmp / "bin" / name).chmod(0o755)
    term = tmp / "home" / ".wine" / "drive_c" / "MT5" / "ICMarkets"
    for rel, text in {"terminal64.exe": "exe", "Config/servers.dat": "servers", "Config/accounts.dat": "LOGIN",
                      "bases/ICMarketsSC-Demo/history/XAUUSD/2025.hcc": "bars", "logs/20251207.log": "log",
                      "MQL5/Experts/x.ex5": "ea"}.items():
        (term / rel).parent.mkdir(parents=True, exist_ok=True)
        (term / rel).write_text(text)
    sysd = tmp / "root" / "etc" / "systemd" / "system"
    sysd.mkdir(parents=True)
    (sysd / "goldbot-bridge@.service").write_text("[Service]\n")
    (tmp / "root" / "etc" / "goldbot").mkdir(parents=True)
    (tmp / "root" / "etc" / "goldbot" / "role").write_text("mt5\n")
    (tmp / "root" / "etc" / "goldbot" / "bridge-token").write_text("TOKEN\n")
    (tmp / "root" / "usr" / "local" / "sbin").mkdir(parents=True)
    (tmp / "root" / "usr" / "local" / "sbin" / "goldbot-deploy").write_text("#!/bin/sh\n")
    return {"T": str(tmp), "HOME": str(tmp), "PATH": f"{tmp / 'bin'}:/usr/bin:/bin:/usr/sbin",
            "GOLDBOT_BACKUP_TMP": str(tmp / "work"), "GOLDBOT_STREAM_TIMEOUT_S": "60"}


def _run(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["/bin/sh", str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=120)


def _names(p: Path) -> list[str]:
    p2 = p.with_suffix(".tgz")
    p2.write_bytes(p.read_bytes())
    with tarfile.open(p2) as t:
        return t.getnames()


def test_a_backup_sends_both_parts_without_credentials_or_caches(tmp_path):
    env = _box(tmp_path)
    p = _run(env, "--force", "goldbot-mt5-icm2")
    assert p.returncode == 0, p.stdout + p.stderr
    assert "goldbot-mt5-icm2 wine:" in p.stdout and "stored" in p.stdout
    wine, system = _names(tmp_path / "put-0"), _names(tmp_path / "put-1")
    assert any(n.endswith("Config/servers.dat") for n in wine) and any(n.endswith("terminal64.exe") for n in wine)
    assert not any(n.endswith("accounts.dat") or "/bases" in n or "/logs" in n for n in wine), wine
    assert any(n.endswith("goldbot-bridge@.service") for n in system) and any(n.endswith("etc/goldbot/role") for n in system)
    assert not any("token" in n for n in system), system
    assert not list((tmp_path / "work").glob("*.tar.gz"))            # nothing left on the operator machine
    puts = [ln for ln in (tmp_path / "ssh.log").read_text().splitlines() if "box_backup put" in ln]
    assert len(puts) == 2 and all("-o ConnectTimeout=15" in ln and "--box goldbot-mt5-icm2" in ln for ln in puts)


def test_a_truncated_stream_is_never_sent(tmp_path):
    env = _box(tmp_path)
    (tmp_path / "truncate").touch()
    p = _run(env, "--force", "goldbot-mt5-icm2")
    assert p.returncode == 1 and "nothing sent" in p.stdout
    assert not list(tmp_path.glob("put-*"))


def test_an_archive_holding_a_credential_name_is_never_sent(tmp_path):
    env = _box(tmp_path)
    script = SCRIPT.read_text().replace('--exclude="*/accounts.dat" ', "")   # an exclude lost in an edit
    s2 = tmp_path / "s.sh"
    s2.write_text(script)
    p = subprocess.run(["/bin/sh", str(s2), "--force", "goldbot-mt5-icm2"], capture_output=True, text=True, env=env,
                       timeout=120)
    assert p.returncode == 1 and "credential-like file" in p.stdout, p.stdout
    assert [x.name for x in tmp_path.glob("put-*")] == ["put-0"]          # only the (clean) system part


def test_market_hours_hold_the_backup_unless_forced(tmp_path):
    env = _box(tmp_path)
    script = SCRIPT.read_text().replace('dow=$(date -u +%u); hr=$(date -u +%H)', 'dow=3; hr=12')
    s2 = tmp_path / "s.sh"
    s2.write_text(script)
    p = subprocess.run(["/bin/sh", str(s2), "goldbot-mt5-icm2"], capture_output=True, text=True, env=env, timeout=60)
    assert p.returncode == 75 and "held" in p.stdout
    assert not (tmp_path / "ssh.log").exists()


def test_a_box_name_that_is_not_an_alias_is_refused(tmp_path):
    env = _box(tmp_path)
    p = _run(env, "--force", "10.0.0.1;x")
    assert p.returncode == 1 and "not an ssh alias" in p.stdout


def test_shellcheck_is_clean():
    sc = subprocess.run(["sh", "-c", "command -v shellcheck"], capture_output=True, text=True).stdout.strip()
    if not sc:
        pytest.skip("shellcheck not installed")
    r = subprocess.run([sc, "-s", "sh", str(SCRIPT)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_module_imports_without_the_engine():
    out = subprocess.run([sys.executable, "-c", "import goldbot.ops.box_backup, sys; "
                          "print(any(m.startswith('goldbot.engine') for m in sys.modules))"],
                         capture_output=True, text=True, cwd=REPO).stdout.strip()
    assert out == "False"
