"""서버 크롬 화면 — 사이트의 'CGV 화면'에서 서버 크롬을 보고 조작한다.

서버의 가상 화면(Xvnc, deploy/cgv-screen.service)에 크롬을 띄워 두고, 그 VNC 를
유닉스 소켓으로만 연다(TCP 포트 없음). 브라우저의 noVNC 는 이 웹소켓으로 붙고,
여기서 소켓과 바이트를 그대로 주고받는다.

웹소켓은 http 미들웨어(비밀번호 게이트)를 거치지 않으므로 여기서 직접 막는다.
"""
from __future__ import annotations

import asyncio
import os
import secrets
from urllib.parse import urlparse

from fastapi import WebSocket

from server import auth
from server.paths import data_dir

SERVER_AGENT_ID = "server"  # 서버 전용 토큰으로 붙은 에이전트는 늘 이 이름으로 기록한다
SOCKET_PATH = os.environ.get("CGV_SCREEN_SOCKET") or os.path.join(data_dir("cgvmacro"), "screen.sock")
TOKEN_PATH = os.path.join(data_dir("cgvmacro"), "server_agent_token")


def available() -> bool:
    return os.path.exists(SOCKET_PATH)


def page_url() -> str:
    base = os.environ.get("UNIFI_PUBLIC_URL", "https://unifi.kacarong.kr").rstrip("/")
    return f"{base}/apps/cgvmacro/screen.html"


def server_agent_token() -> str:
    """서버 에이전트(deploy/cgv-agent.service)가 쓰는 토큰. 없으면 만든다.

    설정 화면의 에이전트 토큰(PC 에이전트용)과 따로 둬서, 그 값을 바꿔도
    서버 에이전트는 끊기지 않는다.
    """
    if not os.path.exists(TOKEN_PATH):
        fd = os.open(TOKEN_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(secrets.token_hex(24))
    with open(TOKEN_PATH, encoding="utf-8") as fh:
        return fh.read().strip()


def allowed(ws: WebSocket) -> bool:
    """로그인한 사람만, 이 사이트 페이지에서 연 연결만 받는다."""
    origin = ws.headers.get("origin")
    if origin and urlparse(origin).netloc != ws.headers.get("host"):
        return False
    return not auth.enabled() or auth.valid(ws.cookies.get(auth.COOKIE_NAME))


async def bridge(ws: WebSocket) -> None:
    if not allowed(ws):
        await ws.close(code=4401)
        return
    try:
        reader, writer = await asyncio.open_unix_connection(SOCKET_PATH)
    except OSError:
        await ws.close(code=4503)
        return
    await ws.accept()

    async def browser_to_vnc() -> None:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                return
            data = msg.get("bytes") or (msg.get("text") or "").encode()
            writer.write(data)
            await writer.drain()

    async def vnc_to_browser() -> None:
        while chunk := await reader.read(65536):
            await ws.send_bytes(chunk)

    tasks = [asyncio.create_task(browser_to_vnc()), asyncio.create_task(vnc_to_browser())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        writer.close()
        try:
            await ws.close()
        except RuntimeError:
            pass  # 브라우저 쪽이 이미 끊음
