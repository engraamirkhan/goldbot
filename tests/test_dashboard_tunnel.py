"""SEC-7: the dashboard tunnel runs unprivileged and survives a reboot, the owner is told a new address privately, health
says when it is down, and the API publishes neither its docs pages nor its schema."""
from __future__ import annotations

import asyncio
import http.server
import json
import re
import socket
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from goldbot.api.app import create_app
from goldbot.ops import dashboard_address as A
from goldbot.ops import health
from goldbot.ops.checks import dashboard_tunnel as D
from goldbot.telegram import bot as botmod
from tests.test_health import make_ctx

ROOT = Path(__file__).resolve().parents[1]
UNIT = ROOT / "goldbot" / "ops" / "linux" / "systemd" / "goldbot-dashboard-tunnel.service"
HOST = "four-made-up-words.trycloudflare.com"


def _directives() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in UNIT.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            out.setdefault(k, []).append(v)
    return out


# ------------------------------------------------------------------------------------------------ the unit
def test_the_tunnel_runs_without_privileges_and_cannot_see_goldbot():
    d = _directives()
    assert d["DynamicUser"] == ["yes"] and "User" not in d
    for k, v in {"NoNewPrivileges": "true", "ProtectSystem": "strict", "ProtectHome": "true", "PrivateTmp": "true",
                 "PrivateDevices": "true", "ProtectProc": "invisible", "CapabilityBoundingSet": "",
                 "AmbientCapabilities": "", "RestrictNamespaces": "true", "MemoryDenyWriteExecute": "true"}.items():
        assert d[k] == [v], k
    hidden = " ".join(d["InaccessiblePaths"]).split()
    assert {"-/opt/goldbot", "-/var/lib/goldbot", "-/etc/goldbot"} <= set(hidden)
    assert "ReadWritePaths" not in d and "StateDirectory" not in d
    assert "link-local" in d["IPAddressDeny"][0]                 # the provider's metadata service


def test_the_tunnel_starts_at_boot_and_never_gives_up():
    d = _directives()
    assert d["WantedBy"] == ["multi-user.target"] and d["Restart"] == ["always"] and d["StartLimitIntervalSec"] == ["0"]
    assert int(d["RestartSec"][0]) >= 5 and "RestartMaxDelaySec" in d      # each start asks for a new address


def test_the_tunnel_carries_the_dashboard_only_and_answers_where_the_reader_asks():
    [cmd] = _directives()["ExecStart"]
    assert cmd.startswith("/usr/bin/cloudflared ") and "--no-autoupdate" in cmd
    assert re.findall(r"--url (\S+)", cmd) == ["http://127.0.0.1:8787"]
    assert "http://" + re.findall(r"--metrics (\S+)", cmd)[0] == A.METRICS
    assert "token" not in cmd


# ------------------------------------------------------------------------------------------------ reading the address
class _Cloudflared:
    """cloudflared's two local endpoints, as 2026.10.0 answers them."""

    def __init__(self, ready: int = 200, body: bytes | None = None) -> None:
        answers = {"/ready": (ready, b'{"status":200,"readyConnections":1}'),
                   "/quicktunnel": (200, body if body is not None else json.dumps({"hostname": HOST}).encode())}

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                code, data = answers[self.path]
                self.send_response(code)
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a: Any) -> None:
                pass
        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"

    def __enter__(self) -> str:
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return self.url

    def __exit__(self, *a: object) -> None:
        self.srv.shutdown()
        self.srv.server_close()


def test_the_address_is_read_from_cloudflared_itself():
    with _Cloudflared() as url:
        assert A.read_address(url) == f"https://{HOST}"


def test_an_address_without_a_connection_is_no_address():
    with _Cloudflared(ready=503) as url:
        assert A.read_address(url) is None
    assert A.read_address(url) is None                                       # nothing listens any more


@pytest.mark.parametrize("body", [b"", b"[]", b"{}", b'{"hostname": null}', b'{"hostname": ""}', b"\xff\xfe",
                                  b'{"hostname": "evil.example.com"}', b'{"hostname": "x.trycloudflare.com/@evil"}',
                                  b'{"hostname": "x.trycloudflare.com\\n"}'])
def test_anything_but_a_quick_tunnel_name_is_no_address(body):
    with _Cloudflared(body=body) as url:
        assert A.read_address(url) is None


@pytest.mark.parametrize("first", [b"", b"HTTP/1.0 200 OK\r\n\r\n"])
def test_an_answer_that_drips_or_never_ends_cannot_hold_the_alerts(monkeypatch, first):
    """A byte at a time, in the header or the body: each read is in time, so only a limit on the whole ends it."""
    monkeypatch.setattr(A, "TIMEOUT_S", 0.5)
    srv = socket.create_server(("127.0.0.1", 0))
    stop = threading.Event()

    def drip() -> None:
        con, _ = srv.accept()
        with con:
            try:
                con.sendall(first)
                while not stop.wait(0.05):
                    con.sendall(b"x")
            except OSError:
                pass

    t = threading.Thread(target=drip, daemon=True)
    t.start()
    try:
        t0 = time.monotonic()
        assert A.read_address(f"http://127.0.0.1:{srv.getsockname()[1]}") is None
        assert time.monotonic() - t0 < 5
    finally:
        stop.set()
        srv.close()
        t.join(5)


def test_an_oversized_answer_is_dropped():
    with _Cloudflared(body=json.dumps({"hostname": HOST, "pad": "x" * (2 * A.MAX_BYTES)}).encode()) as url:
        assert A.read_address(url) is None


# ------------------------------------------------------------------------------------------------ telling the owner
def test_each_address_is_told_once_and_only_its_hash_is_stored(tmp_path):
    first, second = f"https://{HOST}", "https://another-one.trycloudflare.com"
    assert not A.told(tmp_path, first)
    A.record_told(tmp_path, first)
    assert A.told(tmp_path, first) and not A.told(tmp_path, second)
    A.record_told(tmp_path, second)
    assert A.told(tmp_path, second) and not A.told(tmp_path, first)           # the newest address is the one that counts
    [db] = tmp_path.glob("*.db")
    assert b"trycloudflare" not in db.read_bytes() and db.stat().st_mode & 0o077 == 0


class _Sender:
    def __init__(self, fail: int = 0, blocked: tuple[int, ...] = ()) -> None:
        self.blocked, self.tries = blocked, 0
        self.sent: list[tuple[int, str, dict[str, Any]]] = []
        self.fail = fail

    async def send_message(self, uid: int, text: str, **kw: Any) -> None:
        self.tries += 1
        if uid in self.blocked:
            raise RuntimeError("Forbidden: bot was blocked by the user")
        if self.fail:
            self.fail -= 1
            raise RuntimeError("telegram is down")
        self.sent.append((uid, text, kw))


@pytest.fixture(autouse=True)
def _enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(botmod, "enabled_here", lambda: True)


def _bot(tmp_path: Path, sender: _Sender, owners: tuple[int, ...] = (7,)) -> botmod.TelegramBot:
    b = object.__new__(botmod.TelegramBot)
    b.owner_ids, b.state_dir, b.app = set(owners), str(tmp_path), SimpleNamespace(bot=sender)
    b._address, b._address_left, b._address_tries = None, set(), 0
    return b


def test_the_owner_gets_a_new_address_once_and_without_a_preview(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(botmod, "read_address", lambda: f"https://{HOST}")
    s = _Sender()
    b = _bot(tmp_path, s)
    for _ in range(3):
        asyncio.run(b._address_pass())
    [(uid, text, kw)] = s.sent
    assert uid == 7 and f"https://{HOST}" in text and "sign in" in text
    assert kw["disable_web_page_preview"] is True                # Telegram's servers never open the dashboard
    assert HOST not in caplog.text


def test_a_failed_send_is_tried_again_and_never_logs_the_address(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(botmod, "read_address", lambda: f"https://{HOST}")
    s = _Sender(fail=1)
    b = _bot(tmp_path, s)
    asyncio.run(b._address_pass())
    assert s.sent == [] and not A.told(tmp_path, f"https://{HOST}")
    asyncio.run(b._address_pass())
    assert len(s.sent) == 1
    assert HOST not in caplog.text


def test_an_address_that_cannot_be_recorded_is_not_sent_every_minute(tmp_path, monkeypatch):
    def full(*a: object) -> None:
        raise sqlite3.OperationalError("database or disk is full")
    monkeypatch.setattr(botmod, "read_address", lambda: f"https://{HOST}")
    s = _Sender()
    b = _bot(tmp_path, s)
    with monkeypatch.context() as m:
        m.setattr(botmod, "record_told", full)
        asyncio.run(b._address_pass())
        asyncio.run(b._address_pass())
    asyncio.run(b._address_pass())
    assert len(s.sent) == 1 and A.told(tmp_path, f"https://{HOST}")


def test_nothing_on_that_port_is_believed_while_the_unit_is_disabled(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod, "enabled_here", lambda: False)
    monkeypatch.setattr(botmod, "read_address", lambda: f"https://{HOST}")
    s = _Sender()
    asyncio.run(_bot(tmp_path, s)._address_pass())
    assert s.sent == [] and not A.told(tmp_path, f"https://{HOST}")


def test_a_restart_does_not_send_the_same_address_again(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod, "read_address", lambda: f"https://{HOST}")
    first, second = _Sender(), _Sender()
    asyncio.run(_bot(tmp_path, first)._address_pass())
    asyncio.run(_bot(tmp_path, second)._address_pass())
    assert len(first.sent) == 1 and second.sent == []


@pytest.mark.parametrize("blocked", [7, 8])
def test_a_user_who_blocked_the_bot_does_not_make_the_other_get_it_every_minute(tmp_path, monkeypatch, blocked):
    monkeypatch.setattr(botmod, "read_address", lambda: f"https://{HOST}")
    s = _Sender(blocked=(blocked,))
    b = _bot(tmp_path, s, owners=(7, 8))
    for _ in range(30):
        asyncio.run(b._address_pass())
    assert [uid for uid, _, _ in s.sent] == [15 - blocked] and A.told(tmp_path, f"https://{HOST}")
    assert s.tries == 1 + botmod.ADDRESS_TRIES                       # the blocked one is not tried for ever


def test_a_user_missed_once_gets_it_on_the_next_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod, "read_address", lambda: f"https://{HOST}")
    s = _Sender(fail=1)
    b = _bot(tmp_path, s, owners=(7, 8))
    for _ in range(3):
        asyncio.run(b._address_pass())
    assert sorted(uid for uid, _, _ in s.sent) == [7, 8]


def test_an_address_that_reached_nobody_is_not_recorded_and_is_tried_on(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod, "read_address", lambda: f"https://{HOST}")
    s = _Sender(blocked=(7, 8))
    b = _bot(tmp_path, s, owners=(7, 8))
    for _ in range(30):
        asyncio.run(b._address_pass())
    assert s.tries == 60 and not A.told(tmp_path, f"https://{HOST}")
    s.blocked = ()
    asyncio.run(b._address_pass())
    assert len(s.sent) == 2 and A.told(tmp_path, f"https://{HOST}")


def test_the_pump_asks_for_the_address(tmp_path, monkeypatch):
    b = _bot(tmp_path, _Sender())
    b.poll_s, b.outbox, b.deploy = 0.01, object(), None  # type: ignore[assignment]
    asked: list[int] = []

    async def nothing(*a: object) -> None:
        pass

    async def address() -> None:
        asked.append(1)
    for name in ("_outbox_pass", "_automode_pass", "_digest_pass", "_limits_pass"):
        monkeypatch.setattr(b, name, nothing)
    monkeypatch.setattr(b, "_start_health_pass", lambda: None)
    monkeypatch.setattr(b, "_address_pass", address)

    async def go() -> None:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(b._pump(), 0.3)
    asyncio.run(go())
    assert asked


def test_no_tunnel_no_message(tmp_path, monkeypatch):
    monkeypatch.setattr(botmod, "read_address", lambda: None)
    s = _Sender()
    asyncio.run(_bot(tmp_path, s)._address_pass())
    assert s.sent == [] and not list(tmp_path.iterdir())


# ------------------------------------------------------------------------------------------------ the health line
def _check(tmp_path: Path, address: str | None) -> health.Check | None:
    return health.check_dashboard_tunnel(make_ctx(tmp_path, address_reader=lambda: address))


def test_a_connected_tunnel_is_ok_once_the_owner_has_the_address(tmp_path):
    c = _check(tmp_path, f"https://{HOST}")
    assert c is not None and c.status == "warn" and "not been sent" in c.reason
    A.record_told(tmp_path, f"https://{HOST}")
    c = _check(tmp_path, f"https://{HOST}")
    assert c is not None and c.status == "ok"
    assert HOST not in c.reason


def test_a_tunnel_without_a_connection_fails_and_reaches_the_owner(tmp_path):
    c = _check(tmp_path, None)
    assert c is not None and c.status == "fail" and "RUNBOOK" in c.reason
    assert health._alerting(c.name, c.status)


def test_an_unreadable_record_is_never_ok(tmp_path, monkeypatch):
    def boom(*a: object) -> bool:
        raise sqlite3.OperationalError("locked")
    monkeypatch.setattr(D, "told", boom)
    c = _check(tmp_path, f"https://{HOST}")
    assert c is not None and c.status == "warn" and "can't check" in c.reason


def test_only_a_host_with_the_unit_enabled_has_the_line(tmp_path):
    assert health.check_dashboard_tunnel(make_ctx(tmp_path)) is None
    wants = tmp_path / "multi-user.target.wants"
    assert not D.enabled_here(tmp_path)
    wants.mkdir()
    (wants / UNIT.name).symlink_to("/etc/systemd/system/" + UNIT.name)        # its target need not exist here
    assert D.enabled_here(tmp_path)


@pytest.mark.parametrize("on", [True, False])
def test_the_health_run_asks_the_tunnel_where_its_unit_is_enabled(tmp_path, monkeypatch, on):
    monkeypatch.setattr(health, "enabled_here", lambda: on)
    ctx = health.HealthContext.from_runtime(tmp_path)
    assert ctx.address_reader is (A.read_address if on else None)


# ------------------------------------------------------------------------------------------------ the API
@pytest.mark.parametrize("dist", [False, True])
def test_the_api_serves_neither_docs_nor_schema(tmp_path, dist):
    web = tmp_path / "dist"
    if dist:                                              # production: an unknown path is the dashboard's own page
        (web / "assets").mkdir(parents=True)
        (web / "index.html").write_text("<title>goldbot</title>")
    c = TestClient(create_app(tmp_path / "state", web_dist=web))
    for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
        r = c.get(path)
        assert "swagger" not in r.text.lower() and "redoc" not in r.text.lower() and '"paths"' not in r.text
        assert r.status_code == (200 if dist else 404)


def test_the_schema_is_still_exported_for_the_web_client(tmp_path):
    schema = create_app(tmp_path, web_dist=tmp_path / "none").openapi()
    assert schema == json.loads((ROOT / "web" / "openapi.json").read_text())
