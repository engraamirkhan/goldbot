"""SRE-BRAIN-MEMORY: on the brain a runaway job is stopped before it takes an engine (the exits) down with it."""
from pathlib import Path

UNITS = Path(__file__).resolve().parents[1] / "goldbot" / "ops" / "linux" / "systemd"


def _kv(name: str) -> dict[str, str]:
    lines = (UNITS / name).read_text(encoding="utf-8").splitlines()
    return dict(ln.split("=", 1) for ln in lines if "=" in ln and not ln.startswith("#"))


def _gib(v: str) -> float:
    assert v.endswith("G"), v
    return float(v[:-1])


def test_the_scheduler_has_a_memory_ceiling_above_its_measured_peak_and_below_the_host():
    kv = _kv("goldbot-scheduler.service")
    assert 5.0 < _gib(kv["MemoryHigh"]) < _gib(kv["MemoryMax"]) <= 8.0      # peak 5.0 GiB (12-26), host 11.6 GiB
    assert _gib(kv["MemorySwapMax"]) <= 1.0                                 # swap is compressed RAM on a rebuilt brain
    assert kv["OOMPolicy"] == "continue"                                    # a killed job never stops the scheduler


def test_the_kernel_takes_a_job_before_the_scheduler_and_the_scheduler_before_an_engine():
    engine, sched, job = (int(_kv(n)["OOMScoreAdjust"]) for n in
                          ("goldbot-engine@.service", "goldbot-scheduler.service", "goldbot-run-job@.service"))
    assert engine < 0 < sched < job
