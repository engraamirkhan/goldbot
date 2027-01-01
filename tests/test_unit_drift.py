"""ROOT-UNIT-DRIFT: a deploy installs no systemd unit, so health compares what root installed with the repo's copies."""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest

from goldbot.ops import health
from goldbot.ops.checks import unit_drift as U
from tests.test_health import make_ctx

ROOT = Path(__file__).resolve().parents[1]
LINUX = ROOT / "goldbot" / "ops" / "linux"
ETC = Path("etc/systemd/system")


@pytest.fixture
def host(tmp_path: Path) -> Path:
    """A brain whose units are the repo's, as brain_bootstrap.sh installs them."""
    d = tmp_path / "host" / ETC
    d.mkdir(parents=True)
    for name in U.EXPECTED:
        shutil.copy(LINUX / "systemd" / name, d / name)
    return tmp_path / "host"


def _check(tmp_path: Path, host: Path) -> health.Check:
    c = health.check_unit_drift(make_ctx(tmp_path, units_root=host))
    assert c is not None
    return c


def test_the_repos_own_units_are_ok(tmp_path, host):
    c = _check(tmp_path, host)
    assert c.status == "ok" and str(len(U.EXPECTED)) in c.reason


def test_the_expected_units_are_the_ones_the_bootstrap_installs():
    s = (LINUX / "brain_bootstrap.sh").read_text(encoding="utf-8")
    [loop] = re.findall(r"^for u in (.*?); do install .*goldbot-\$u\.service", s, re.M)
    named = {f"goldbot-{u}.service" for u in loop.split()} | set(re.findall(r'systemd/(goldbot-[\w@-]+\.\w+)"', s))
    assert set(U.EXPECTED) == named


def test_a_changed_unit_is_named(tmp_path, host):
    f = host / ETC / "goldbot-api.service"
    f.write_text(f.read_text().replace("NoNewPrivileges=true", "NoNewPrivileges=false"))
    c = _check(tmp_path, host)
    assert c.status == "warn" and "differs: goldbot-api.service" in c.reason and "goldbot-news" not in c.reason


def test_comments_and_blank_lines_are_not_a_difference(tmp_path, host):
    f = host / ETC / "goldbot-api.service"
    f.write_text("# a note\n\n; another\n" + f.read_text().replace("[Service]", "\n[Service]  "))
    assert _check(tmp_path, host).status == "ok"


def test_the_order_and_the_section_of_a_line_count(tmp_path, host):
    f = host / ETC / "goldbot-api.service"
    lines = f.read_text().splitlines()
    f.write_text("\n".join(lines[::-1]))
    assert "goldbot-api.service" in _check(tmp_path, host).reason


def test_a_missing_unit_is_named(tmp_path, host):
    (host / ETC / "goldbot-dashboard-tunnel.service").unlink()
    c = _check(tmp_path, host)
    assert c.status == "warn" and "not installed: goldbot-dashboard-tunnel.service" in c.reason


def test_a_unit_the_repo_does_not_have_is_named(tmp_path, host):
    (host / ETC / "goldbot-handmade.service").write_text("[Service]\nExecStart=/bin/true\n")
    c = _check(tmp_path, host)
    assert c.status == "warn" and "not in the repo: goldbot-handmade.service" in c.reason


def test_files_systemd_ignores_and_enable_links_are_left_out(tmp_path, host):
    d = host / ETC
    (d / "goldbot-api.service.bak").write_text("old")
    (d / "other.service").write_text("[Service]\n")
    (d / "multi-user.target.wants").mkdir()
    (d / "multi-user.target.wants" / "goldbot-api.service").symlink_to(d / "goldbot-api.service")
    assert _check(tmp_path, host).status == "ok"


@pytest.mark.parametrize("where", ["run/systemd/transient", "run/systemd/system", "etc/systemd/system.control"])
def test_a_unit_outside_the_installed_directory_is_named_even_when_it_matches(tmp_path, host, where):
    d = host / where
    d.mkdir(parents=True)
    shutil.copy(LINUX / "systemd" / "goldbot-api.service", d)
    c = _check(tmp_path, host)
    assert c.status == "warn" and "goldbot-api.service" in c.reason and where in c.reason


@pytest.mark.parametrize("name, made_by, how", [
    ("goldbot-rule4-1767225600.timer", "goldbot/ops/linux/goldbot-deploy-all.sh", "--unit=goldbot-rule4-"),
    ("goldbot-deploy-watch-1767225600.service", "goldbot/ops/linux/goldbot-deploy.sh", '--unit "goldbot-deploy-watch-'),
    ("goldbot-deploy-manual-1767225600.service", "scripts/release.sh", "--unit goldbot-deploy-manual-")])
def test_the_deploy_tools_own_one_off_units_are_declared_where_they_make_them(tmp_path, host, name, made_by, how):
    assert how in (ROOT / made_by).read_text()
    transient = host / "run/systemd/transient"
    transient.mkdir(parents=True)
    (transient / name).write_text("[Service]\n")
    assert _check(tmp_path, host).status == "ok"
    for where in ("run/systemd/system", "etc/systemd/system"):                # anywhere else nobody declared it
        f = host / where / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("[Service]\n")
        assert name in _check(tmp_path, host).reason
        f.unlink()


# ------------------------------------------------------------------------------------------------ drop-ins
def _dropin(host: Path, unit: str, conf: str, text: str) -> None:
    d = host / ETC / f"{unit}.d"
    d.mkdir(exist_ok=True)
    (d / conf).write_text(text)


def test_the_declared_memory_limits_are_not_flagged(tmp_path, host):
    runbook = (ROOT / "docs" / "RUNBOOK.md").read_text(encoding="utf-8")
    made = re.findall(r"^printf '%s\\n' (.*) \| sudo tee /etc/systemd/system/(\S+)\.d/(\S+)$", runbook, re.M)
    assert {(u, c) for _, u, c in made} == {("goldbot-scheduler.service", "memory.conf"),
                                            ("goldbot-engine@.service", "memory.conf")}
    for words, unit, conf in made:                                # exactly what RUNBOOK 0.8 writes
        _dropin(host, unit, conf, "\n".join(w.strip("'") for w in words.split()) + "\n")
    _dropin(host, "goldbot-scheduler.service", "raw.conf", "[Service]\nReadWritePaths=/opt/goldbot/raw\n")
    c = _check(tmp_path, host)
    assert c.status == "ok", c.reason


def test_a_declared_drop_in_with_another_value_is_named(tmp_path, host):
    _dropin(host, "goldbot-scheduler.service", "memory.conf", "[Service]\nMemoryMax=64G\n")
    c = _check(tmp_path, host)
    assert c.status == "warn" and "goldbot-scheduler.service.d/memory.conf" in c.reason


@pytest.mark.parametrize("unit", ["goldbot-api.service", "goldbot-engine@icm-demo.service", "goldbot-.service", "service"])
def test_an_undeclared_drop_in_is_named(tmp_path, host, unit):
    _dropin(host, unit, "override.conf", "[Service]\nUser=root\n")
    c = _check(tmp_path, host)
    assert c.status == "warn" and f"{unit}.d/override.conf" in c.reason


def _instance_dropin() -> str:
    """What RUNBOOK 0.3c W5 writes on the brain."""
    runbook = (ROOT / "docs" / "RUNBOOK.md").read_text(encoding="utf-8")
    [words] = re.findall(r"printf '%s\\n' ('\[Service\]' 'ExecStart=' .*?) \| sudo install .*goldbot-bridge-tunnel@vantage-247", runbook)
    return "\n".join(re.findall(r"'([^']*)'", words)) + "\n"


@pytest.mark.parametrize("account, port", [("vantage-247", 8766), ("vantage-live-obs", 8767)])
def test_the_tunnels_second_bridge_drop_in_is_declared_for_any_account_and_port(tmp_path, host, account, port):
    text = _instance_dropin().replace(":8766 mt5@", f":{port} mt5@")
    assert f":{port} mt5@" in text
    _dropin(host, f"goldbot-bridge-tunnel@{account}.service", "goldbot-instance.conf", text)
    c = _check(tmp_path, host)
    assert c.status == "ok", c.reason


@pytest.mark.parametrize("unit, old, new", [
    ("goldbot-bridge-tunnel@vantage-247.service", "127.0.0.1:8766 mt5@", "0.0.0.0:8766 mt5@"),
    ("goldbot-bridge-tunnel@vantage-247.service", "[Service]", "[Service]\nUser=root"),
    ("goldbot-bridge-tunnel@.service", "", ""),                 # for every account at once: nobody's to install
    ("goldbot-bridge-tunnel.service", "", ""), ("goldbot-engine@vantage-247.service", "", "")])
def test_only_the_port_of_that_drop_in_may_differ(tmp_path, host, unit, old, new):
    _dropin(host, unit, "goldbot-instance.conf", _instance_dropin().replace(old, new, 1))
    c = _check(tmp_path, host)
    assert c.status == "warn" and f"{unit}.d/goldbot-instance.conf" in c.reason


@pytest.mark.parametrize("brain", [True, False])
def test_the_health_run_compares_the_units_on_the_brain(tmp_path, monkeypatch, brain):
    monkeypatch.setattr(health, "brain_root", lambda: tmp_path if brain else None)
    assert health.HealthContext.from_runtime(tmp_path).units_root == (tmp_path if brain else None)


def test_the_declared_drop_ins_say_what_their_unit_says():
    """A limit changed in the unit but not in its drop-in would be overridden on the running brain, unseen."""
    for conf in (LINUX / "systemd" / "dropins").glob("*.d/*.conf"):
        if conf.name == "goldbot-instance.conf":                         # made to replace its unit's command
            continue
        unit = [x.strip() for x in (LINUX / "systemd" / conf.parent.name.removesuffix(".d")).read_text().splitlines()]
        for line in U.directives(conf.read_text()):
            key, _, val = line.partition("=")
            if key == "ReadWritePaths":                                  # a list: the drop-in adds to it
                assert re.search(rf"^ReadWritePaths=.*{re.escape(val)}(\s|$)", "\n".join(unit), re.M)
            else:
                assert line in unit, conf


# ------------------------------------------------------------------------------------------------ cannot read
@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
def test_a_unit_that_cannot_be_read_says_so(tmp_path, host):
    f = host / ETC / "goldbot-api.service"
    f.chmod(0)
    c = _check(tmp_path, host)
    assert c.status == "warn" and "can't read: goldbot-api.service" in c.reason


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
def test_a_directory_that_cannot_be_read_says_so(tmp_path, host):
    _dropin(host, "goldbot-api.service", "x.conf", "[Service]\n")
    d = host / ETC / "goldbot-api.service.d"
    d.chmod(0)
    try:
        c = _check(tmp_path, host)
    finally:
        d.chmod(0o755)
    assert c.status == "warn" and "can't read: goldbot-api.service.d" in c.reason


def test_a_host_without_the_unit_directory_is_never_ok(tmp_path):
    c = _check(tmp_path, tmp_path / "nothing")
    assert c.status == "warn" and "can't read: etc/systemd/system" in c.reason


def test_a_masked_unit_differs(tmp_path, host):
    f = host / ETC / "goldbot-api.service"
    f.unlink()
    f.symlink_to("/dev/null")
    assert "differs: goldbot-api.service" in _check(tmp_path, host).reason


def test_a_checkout_without_its_units_is_never_ok(tmp_path, host, monkeypatch):
    monkeypatch.setattr(U, "REPO_UNITS", tmp_path / "gone")
    c = _check(tmp_path, host)
    assert c.status == "warn" and "can't check" in c.reason


def test_only_the_brain_has_the_line(tmp_path):
    assert health.check_unit_drift(make_ctx(tmp_path)) is None
    role = tmp_path / "etc" / "goldbot" / "role"
    assert U.brain_root(tmp_path) is None
    role.parent.mkdir(parents=True)
    role.write_text("mt5\n")
    assert U.brain_root(tmp_path) is None
    role.write_text("brain\n")
    assert U.brain_root(tmp_path) == tmp_path
