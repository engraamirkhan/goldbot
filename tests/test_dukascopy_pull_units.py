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


def test_service_is_hardened_beyond_the_write_paths():
    """Security review of afda82e0: no capabilities, IP and unix sockets only, the systemd sandbox set."""
    kv = _kv((UNITS / "goldbot-dukascopy-pull.service").read_text())
    want = {"CapabilityBoundingSet": "", "RestrictAddressFamilies": "AF_INET AF_INET6 AF_UNIX",
            "ProtectKernelModules": "true", "ProtectKernelLogs": "true", "ProtectClock": "true",
            "ProtectHostname": "true", "LockPersonality": "true", "RestrictNamespaces": "true",
            "RestrictRealtime": "true", "SystemCallArchitectures": "native",
            "SystemCallFilter": "@system-service", "UMask": "0027"}
    for k, v in want.items():
        assert kv.get(k) == v, k


def test_the_build_budget_fits_the_units_timeout_for_two_years():
    """January pulls two years; each build plus its coverage check must end before systemd kills the unit."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("dp_units", ROOT / "scripts" / "dukascopy_pull.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    kv = _kv((UNITS / "goldbot-dukascopy-pull.service").read_text())
    m = re.fullmatch(r"(\d+)h", kv["TimeoutStartSec"])
    assert m
    assert 2 * (mod.BUILD_TIMEOUT_S + mod.COVERAGE_TIMEOUT_S) < int(m.group(1)) * 3600


def test_holdout_exemption_reads_ts_only():
    """Quant ruling on the holdout (review of afda82e0): the LIVE_EXEMPT entry for scripts.dukascopy_pull holds only
    while it reads nothing but ts_utc."""
    import ast
    src = (ROOT / "scripts" / "dukascopy_pull.py").read_text()
    calls = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call)
             and getattr(n.func, "attr", "") in {"read_parquet", "read_csv", "read_table"}]
    assert calls, "dukascopy_pull no longer reads bars: drop it from LIVE_EXEMPT"
    for c in calls:
        kw = {k.arg: k.value for k in c.keywords}
        assert "columns" in kw and ast.literal_eval(kw["columns"]) == ["ts_utc"], \
            "LIVE_EXEMPT reason for scripts.dukascopy_pull says it reads only ts_utc"
