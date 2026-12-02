"""The weekly pull's units (ADR 0118): least privilege, writes only under the data root, and the timer fires after the
discovery window and before the Saturday 06:00 retrain that loads the inbox."""
import re
import shlex
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UNITS = ROOT / "goldbot" / "ops" / "linux" / "systemd"


def _kv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for ln in text.splitlines():
        k, eq, v = ln.partition("=")
        if eq and not ln.lstrip().startswith("#"):
            out[k.strip()] = v.strip()
    return out


def test_service_runs_the_repo_script_as_goldbot_with_only_the_data_root_writable():
    kv = _kv((UNITS / "goldbot-dukascopy-pull.service").read_text())
    assert kv["User"] == "goldbot" and kv["Type"] == "oneshot"
    assert kv["ProtectSystem"] == "strict" and kv["ReadWritePaths"] == "/opt/goldbot/data"
    assert kv["NoNewPrivileges"] == "true" and kv["PrivateTmp"] == "true"
    argv = shlex.split(kv["ExecStart"])
    assert argv[1] == "/opt/goldbot/scripts/dukascopy_pull.py" and (ROOT / "scripts" / "dukascopy_pull.py").exists()
    assert argv[argv.index("--data-root") + 1] == "/opt/goldbot/data"
    assert argv[argv.index("--mirror") + 1].startswith("/opt/goldbot/data/")      # inside ReadWritePaths
    assert float(argv[argv.index("--pause") + 1]) >= 0.5
    assert "MemoryMax" in kv and "CPUQuota" in kv


def test_timer_fires_saturday_after_discovery_and_before_the_retrain():
    kv = _kv((UNITS / "goldbot-dukascopy-pull.timer").read_text())
    m = re.fullmatch(r"Sat \*-\*-\* (\d\d):(\d\d):00 UTC", kv["OnCalendar"])
    assert m, kv["OnCalendar"]
    minute = int(m.group(1)) * 60 + int(m.group(2))
    assert 4 * 60 + 10 <= minute and minute + 10 < 6 * 60        # discovery ends 04:10, saturday_retrain at 06:00
    assert kv["Persistent"] == "true"
