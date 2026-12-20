"""Offline screen bridge, server-agent authentication and notification regressions.

    /home/claude/unifi-site/.venv/bin/python tests/test_cgvmacro_screen.py

Only a temporary Unix socket is used; no TCP connections or app lifespan tasks.
"""
from __future__ import annotations

import os
import shutil
import socket
import socketserver
import stat
import sys
import tempfile
import threading
from unittest.mock import Mock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
_TMP_BASE = os.path.expanduser("~/.tmp")
os.makedirs(_TMP_BASE, exist_ok=True)
_TMP = tempfile.mkdtemp(prefix="cgv-screen-", dir=_TMP_BASE)
os.environ["UNIFI_DATA_DIR"] = os.path.join(_TMP, "store")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP, "config")
os.environ["UNIFI_PASSWORD"] = "screen-test-password"
os.environ["CGV_SCREEN_SOCKET"] = os.path.join(_TMP, "echo.sock")

from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from server import registry  # noqa: E402

# Other apps start polling workers during router mounting, even without lifespan.
# Mount CGV through the real server entrypoint without starting those workers.
_CGV_SPEC = registry._load_spec(os.path.join(ROOT, "apps", "cgvmacro"))
with patch.object(registry, "discover", return_value=[_CGV_SPEC]):
    from server.main import app  # noqa: E402

from apps.cgvmacro import api, screen, store  # noqa: E402

FAILURES: list[str] = []
CHECKS = 0
WS_PATH = "/api/cgvmacro/screen/ws"
ORIGIN = {"Origin": "http://testserver"}
_CONNECT = socket.socket.connect
_CONNECT_EX = socket.socket.connect_ex


def check(label: str, got, want) -> None:
    global CHECKS
    CHECKS += 1
    if got == want:
        print(f"  ✓ {label}")
    else:
        print(f"  ✗ {label}: got {got!r}, want {want!r}")
        FAILURES.append(label)


def unix_only_connect(sock, address):
    if sock.family != socket.AF_UNIX or address != screen.SOCKET_PATH:
        raise AssertionError(f"unexpected network connection: {address!r}")
    return _CONNECT(sock, address)


def unix_only_connect_ex(sock, address):
    if sock.family != socket.AF_UNIX or address != screen.SOCKET_PATH:
        raise AssertionError(f"unexpected network connection: {address!r}")
    return _CONNECT_EX(sock, address)


def rejected(client, label, headers, code):
    try:
        with client.websocket_connect(WS_PATH, headers=headers) as ws:
            ws.receive_bytes()
    except WebSocketDisconnect as exc:
        check(label, exc.code, code)
    else:
        check(label, "accepted", code)


class Echo(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(5)
        while data := self.request.recv(65536):
            self.request.sendall(data)


def test_gate(client):
    print("1) Websocket cookie, Origin and Unix-socket bridge")
    check("socket env applied before imports", screen.SOCKET_PATH,
          os.environ["CGV_SCREEN_SOCKET"])
    rejected(client, "no cookie rejected", ORIGIN, 4401)
    check("login succeeds", client.post("/api/_login", json={
        "password": os.environ["UNIFI_PASSWORD"]}).status_code, 200)
    check("login issued cookie", bool(client.cookies.get("unifi_auth")), True)
    rejected(client, "foreign Origin rejected", {"Origin": "http://foreign.example"}, 4401)
    check("missing screen unavailable",
          client.get("/api/cgvmacro/monitor/status").json()["screen"], False)
    with socketserver.UnixStreamServer(screen.SOCKET_PATH, Echo) as server:
        thread = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            check("live screen available",
                  client.get("/api/cgvmacro/monitor/status").json()["screen"], True)
            with client.websocket_connect(WS_PATH, headers=ORIGIN) as ws:
                for payload in (b"\x00\xffRFB\n", b"second packet"):
                    ws.send_bytes(payload)
                    echoed = b""
                    while len(echoed) < len(payload):
                        echoed += ws.receive_bytes()
                    check(f"binary echo {payload!r}", echoed, payload)
        finally:
            server.shutdown()
            thread.join(2)
            check("echo thread stopped", thread.is_alive(), False)
    os.unlink(screen.SOCKET_PATH)
    rejected(client, "missing socket closes", ORIGIN, 4503)


def test_agent_auth(client):
    print("2) Server token works without a configured agent token or cookie")
    client.cookies.clear()
    store.update_settings({"agent_token": ""})
    check("agent token unset", store.get_settings()["agent_token"], "")
    token = screen.server_agent_token()
    with open(screen.TOKEN_PATH, encoding="utf-8") as fh:
        check("token persisted", fh.read().strip(), token)
    check("token nonempty", bool(token), True)
    check("token mode", stat.S_IMODE(os.stat(screen.TOKEN_PATH).st_mode), 0o600)
    check("token reused", screen.server_agent_token(), token)
    headers = {"X-Agent-Token": token}
    check("server token claims without cookie", client.post(
        "/api/cgvmacro/agent/claim", headers=headers).status_code, 200)
    check("wrong token rejected", client.post("/api/cgvmacro/agent/claim",
          headers={"X-Agent-Token": "wrong-token"}).status_code != 200, True)
    check("missing token rejected", client.post(
        "/api/cgvmacro/agent/claim").status_code != 200, True)
    return headers


def test_notifications(client, headers):
    print("3) Progress and result Discord notifications")
    notifier = Mock()
    job = store.create_job({"id": "screen-target", "name": "Screen test",
                            "theater": "Test theater", "date": "2026-12-25"}, {})
    path = f"/api/cgvmacro/agent/jobs/{job['id']}"
    # 서버 토큰으로 가져가면 요청한 이름과 상관없이 'server' 로 기록된다
    claimed = client.post("/api/cgvmacro/agent/claim?agent_id=whatever", headers=headers).json()["job"]
    check("server token claim recorded as server", claimed["agent_id"], "server")
    client.post("/api/_login", json={"password": os.environ["UNIFI_PASSWORD"]})
    agents = client.get("/api/cgvmacro/monitor/status").json()["agents"]
    check("server busy while holding a job",
          [(a["id"], a["online"], a["busy"]) for a in agents if a["id"] == "server"], [("server", True, True)])
    client.cookies.clear()
    with patch.object(api.watcher, "_notifier", return_value=notifier), \
         patch.dict(os.environ, {"UNIFI_PUBLIC_URL": "https://screen.example/"}):
        check("notify progress accepted", client.post(path + "/progress", headers=headers,
              json={"message": "Please log in", "notify": True}).status_code, 200)
        check("notify progress sends once", notifier.notify_info.call_count, 1)
        description = notifier.notify_info.call_args.args[1]
        check("progress text included", "Please log in" in description, True)
        check("screen link included", "https://screen.example/apps/cgvmacro/screen.html"
              in description, True)
        notifier.reset_mock()
        check("ordinary progress accepted", client.post(path + "/progress", headers=headers,
              json={"message": "Working"}).status_code, 200)
        check("ordinary progress stays silent", notifier.notify_info.call_count, 0)
        for status, title, body in (
            ("done", "좌석 선점 완료", {"result": {"seat": "H7,H8"}}),
            ("error", "선점 실패", {"error": "No seats left"}),
        ):
            notifier.reset_mock()
            check(f"{status} result accepted", client.post(path + "/result", headers=headers,
                  json={"status": status, **body}).status_code, 200)
            check(f"{status} sends once", notifier.notify_info.call_count, 1)
            args = notifier.notify_info.call_args.args
            check(f"{status} title", title in args[0], True)
            check(f"{status} details", ("H7,H8" if status == "done" else "No seats left")
                  in args[1], True)
            check(f"{status} screen link", "screen.html" in args[1], True)

    print("3-1) Jobs taken by a backup PC agent point to that PC, not the server screen")
    store.update_settings({"agent_token": "pc-tok"})
    job = store.create_job({"id": "pc-target", "name": "PC test"}, {})
    pc = {"X-Agent-Token": "pc-tok"}
    claimed = client.post("/api/cgvmacro/agent/claim?agent_id=mypc", headers=pc).json()["job"]
    check("pc claim keeps its name", claimed["agent_id"], "mypc")
    notifier = Mock()
    with patch.object(api.watcher, "_notifier", return_value=notifier):
        client.post(f"/api/cgvmacro/agent/jobs/{job['id']}/progress", headers=pc,
                    json={"message": "Please log in", "notify": True})
    description = notifier.notify_info.call_args.args[1]
    check("pc notify names the pc", "PC 'mypc'" in description, True)
    check("pc notify has no screen link", "screen.html" in description, False)


if __name__ == "__main__":
    try:
        with patch("socket.socket.connect", new=unix_only_connect), \
             patch("socket.socket.connect_ex", new=unix_only_connect_ex), \
             patch("socket.create_connection", side_effect=AssertionError("network forbidden")):
            # No context manager: avoid starting unrelated app lifespan workers.
            client = TestClient(app)
            try:
                test_gate(client)
                headers = test_agent_auth(client)
                test_notifications(client, headers)
            finally:
                client.close()
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
    print(f"\n{CHECKS - len(FAILURES)} passed, {len(FAILURES)} failed")
    if FAILURES:
        raise SystemExit(1)
