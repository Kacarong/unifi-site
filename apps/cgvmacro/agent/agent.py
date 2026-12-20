"""로컬 PC 에이전트 — 통합 사이트에서 선점 작업을 받아 크롬으로 좌석을 잡는다.

통합 사이트(서버)는 CGV API 폴링/알림만 하고, 로그인된 크롬이 필요한 좌석
선점은 이 스크립트가 맡는다. 윈도우 PC에서 켜두기만 하면 된다.

    python agent.py --server http://192.168.10.9:8000

서버에서는 가상 화면(Xvnc)에 크롬을 띄워 두고 돈다(deploy/cgv-agent.service).
사람은 사이트의 'CGV 화면'으로 그 크롬을 보고 로그인·결제한다.

    python agent.py --server http://127.0.0.1:8090 --screen 1440x960 --token-file …

극장·날짜·회차는 작업 내용대로 에이전트가 직접 고른다. 원본 cgv-macro GUI 로
녹화한 recipe.json(%APPDATA%\\CGV-Ticket-Watcher\\recipe.json)이 있으면 회차
다음 단계(인원·좌석·결제) 클릭에만 쓰고, 없으면 기본 순서로 진행한다.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cgv_macro import cgv_api, paths  # noqa: E402

PERSON_KEYS = {"general": "일반", "teen": "청소년", "senior": "우대"}


class ServerClient:
    def __init__(self, base: str, token: str = "", agent_id: str = "") -> None:
        self.base = base.rstrip("/") + "/api/cgvmacro"
        self.token = token
        self.agent_id = agent_id or socket.gethostname()

    def _request(self, path: str, payload: dict | None = None) -> dict:
        url = self.base + path
        data = json.dumps(payload).encode() if payload is not None else b"{}"
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["X-Agent-Token"] = self.token
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=20) as res:
            return json.load(res)

    def claim(self) -> dict | None:
        query = urllib.parse.urlencode({"agent_id": self.agent_id})
        return self._request(f"/agent/claim?{query}").get("job")

    def progress(self, job_id: str, message: str, status: str | None = None,
                 notify: bool = False) -> None:
        body: dict = {"message": message, "notify": notify}
        if status:
            body["status"] = status
        self._request(f"/agent/jobs/{job_id}/progress", body)

    def finish(self, job_id: str, ok: bool, result: dict | None = None, error: str = "") -> None:
        self._request(
            f"/agent/jobs/{job_id}/result",
            {"status": "done" if ok else "error", "result": result, "error": error},
        )


def load_recipe() -> dict:
    """녹화 파일이 있으면 읽는다. 없으면 빈 녹화 — 기본 순서로 진행한다."""
    recipe_path = os.path.join(paths.data_dir(), "recipe.json")
    if not os.path.exists(recipe_path):
        print(f"녹화 파일 없음({recipe_path}) — 기본 예매 순서로 진행합니다.")
        return {}
    with open(recipe_path, encoding="utf-8") as fh:
        return json.load(fh)


def resolve_job(job: dict) -> dict:
    """작업의 영화·극장을 CGV 화면에 보이는 정확한 이름(과 극장 지역)으로 바꾼다."""
    mov_no, mov_nm = cgv_api.resolve_movie(job.get("movie", ""), job.get("movie_code", ""))
    if mov_nm == mov_no:  # 영화 코드로만 지정된 경우 — 화면에서 찾을 실제 제목을 목록에서 찾는다
        mov_nm = dict(cgv_api.list_movies()).get(mov_no, mov_nm)
    site_no, site_nm, region = cgv_api.resolve_theater(job.get("theater", ""), job.get("theater_code", ""))
    if not region:  # 극장 코드로만 지정된 경우 — 목록에서 이름·지역을 찾는다
        for code, name, reg in cgv_api.list_theaters():
            if code == site_no:
                site_nm, region = name, reg
                break
    return {"mov_no": mov_no, "movie": mov_nm, "site_no": site_no, "theater": site_nm, "region": region}


def pick_showtime(job: dict, where: dict) -> tuple[str, str]:
    """작업에 회차가 지정돼 있으면 그대로, 없으면 지금 예매 가능한 첫 회차를 고른다."""
    showtime = job.get("showtime") or {}
    if showtime.get("time"):
        return showtime["time"], showtime.get("screen", "")

    found = cgv_api.fetch_showtimes(where["mov_no"], where["site_no"], job.get("date", "").replace("-", ""))
    time_from, time_to = job.get("time_from", ""), job.get("time_to", "")
    screen_type = (job.get("screen_type") or "").strip().upper()
    for s in found:
        if (time_from and s.time < time_from) or (time_to and s.time > time_to):
            continue
        if screen_type and screen_type not in f"{s.fmt} {s.screen}".upper():
            continue
        if not s.soldout and not s.controlled and s.remaining > 0:
            return s.time, s.screen
    raise RuntimeError("지금 잡을 수 있는 회차가 없습니다.")


class Browser:
    """크롬 하나를 계속 띄워 두고 작업마다 새 탭을 쓴다.

    좌석을 잡은 탭은 결제할 때까지 그대로 둔다. 사람이 크롬을 닫았으면 다음에 다시 띄운다.
    """

    HOME = "https://cgv.co.kr/"

    def __init__(self, screen_size: tuple[int, int] | None = None) -> None:
        self.screen_size = screen_size
        self.grabber = None

    def alive(self) -> bool:
        if not self.grabber:
            return False
        try:
            self.grabber._ctx.cookies()  # 크롬과 한 번 주고받아 닫힌 탭 소식을 받아 둔다(꺼졌으면 예외)
            return bool(self.grabber._ctx.pages)
        except Exception:  # noqa: BLE001 - 브라우저가 이미 죽음
            return False

    def ensure(self):
        """크롬이 떠 있게 한다. 새로 띄웠으면 CGV 첫 화면을 열어 둔다(로그인하기 쉽게)."""
        if self.alive():
            return self.grabber
        self.close()
        from cgv_macro.replayer import Grabber  # playwright 는 크롬을 띄울 때만 필요

        grabber = Grabber(headless=False, screen_size=self.screen_size)
        try:
            grabber.__enter__()
        except Exception:
            # 크롬이 못 떴으면(예: 가상 화면이 아직 없음) 띄우다 만 playwright 를 꼭 멈춘다.
            # 남겨 두면 다음 시도마다 'Sync API inside the asyncio loop' 로 영영 못 띄운다.
            grabber.close()
            raise
        self.grabber = grabber
        try:
            self.grabber.page.goto(self.HOME, wait_until="domcontentloaded")
        except Exception as exc:  # noqa: BLE001 - 첫 화면이 안 열려도 작업은 진행한다
            print(f"CGV 첫 화면 열기 실패: {exc}")
        return self.grabber

    def new_tab(self):
        grabber = self.ensure()
        grabber.page = grabber.new_page()
        grabber.page.bring_to_front()
        return grabber

    def close_tab(self, grabber) -> None:
        """실패한 작업의 탭을 닫는다. 마지막 탭이면 크롬이 꺼지므로 남긴다."""
        try:
            if len(grabber._ctx.pages) > 1:
                grabber.page.close()
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        if self.grabber:
            try:
                self.grabber.close()
            except Exception:  # noqa: BLE001
                pass
            self.grabber = None


def run_job(client: ServerClient, job: dict, recipe: dict, browser: Browser) -> None:
    job_id = job["id"]
    grab = job.get("grab") or {}
    persons = {ko: int(grab.get(en, 0)) for en, ko in PERSON_KEYS.items() if int(grab.get(en, 0)) > 0}
    preferred = [s.strip().upper() for s in str(grab.get("seats", "")).split(",") if s.strip()]
    where_to_look = "사이트의 'CGV 화면'" if browser.screen_size else "크롬 창"

    client.progress(job_id, "작업 수신 — 크롬 준비 중", status="running")
    where = resolve_job(job)
    hhmm, screen = pick_showtime(job, where)

    grabber = browser.new_tab()
    client.progress(job_id, "CGV 로그인 확인 중")
    if not grabber.quick_login_check():
        client.progress(job_id, f"CGV 로그인이 필요합니다 — {where_to_look}에서 로그인해 주세요(10분 대기)",
                        notify=True)
        if not grabber.wait_login_passive(timeout_s=600):
            browser.close_tab(grabber)
            client.finish(job_id, False, error="CGV 로그인이 확인되지 않았습니다.")
            return

    client.progress(job_id, f"{where['theater']} {job.get('date')} {hhmm} {screen} 회차로 선점 시도")

    ok, seat, message = grabber.replay(
        recipe,
        day=job.get("date", ""),
        hhmm=hhmm,
        movie=where["movie"],
        persons=persons or {"일반": 2},
        preferred=preferred,
        only_preferred=bool(grab.get("seats_only")),
        log=lambda m: client.progress(job_id, m),
        theater=where["theater"],
        theater_region=where["region"],
        screen=screen,
    )

    if ok:
        client.finish(job_id, True, result={"seat": seat, "showtime": hhmm, "message": message})
        print(f"[선점 완료] {seat} — 결제만 하면 됩니다.")
    else:
        browser.close_tab(grabber)
        client.finish(job_id, False, error=message or "좌석 선점 실패")
        print(f"[선점 실패] {message}")


def main() -> None:
    parser = argparse.ArgumentParser(description="unifi-site CGV 선점 에이전트")
    parser.add_argument("--server", required=True, help="통합 사이트 주소 (예: http://192.168.10.9:8000)")
    parser.add_argument("--token", default=os.environ.get("UNIFI_AGENT_TOKEN", ""), help="에이전트 토큰")
    parser.add_argument("--token-file", default="", help="에이전트 토큰을 읽을 파일 (서버 에이전트용)")
    parser.add_argument("--agent-id", default="", help="에이전트 식별자 (기본: 호스트명)")
    parser.add_argument("--interval", type=float, default=3.0, help="작업 확인 주기(초)")
    parser.add_argument("--screen", default="",
                        help="가상 화면 크기(예: 1440x960). 주면 크롬을 바로 띄워 화면을 채우고 계속 켜 둔다")
    args = parser.parse_args()

    token = args.token
    if args.token_file:
        with open(args.token_file, encoding="utf-8") as fh:
            token = fh.read().strip()
    screen_size = tuple(int(n) for n in args.screen.lower().split("x")) if args.screen else None

    client = ServerClient(args.server, token, args.agent_id)
    recipe = load_recipe()
    browser = Browser(screen_size)
    print(f"에이전트 '{client.agent_id}' 시작 — {client.base}")

    while True:
        try:
            if screen_size:
                browser.ensure()  # 사이트 화면에서 언제든 로그인할 수 있게 크롬을 늘 띄워 둔다
            job = client.claim()
            if job:
                print(f"작업 수신: {job['id']} ({job.get('target_name')})")
                try:
                    run_job(client, job, recipe, browser)
                except Exception as exc:  # noqa: BLE001 - 실패해도 에이전트는 계속 돈다
                    print(f"작업 실패: {exc}")
                    client.finish(job["id"], False, error=str(exc))
                continue  # 다음 작업이 있을 수 있으니 바로 재확인
        except urllib.error.URLError as exc:
            print(f"서버 연결 실패: {exc}")
        except Exception as exc:  # noqa: BLE001
            print(f"오류: {exc}")
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
