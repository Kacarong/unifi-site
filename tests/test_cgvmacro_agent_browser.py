"""CGV 에이전트 브라우저 흐름 테스트 — 로그인 뒤 화면을 흉내 낸 연습 페이지로 끝까지 돌린다.

    xvfb-run -a python tests/test_cgvmacro_agent_browser.py

실제 CGV 는 로그인해야 인원·좌석 화면이 열려서, 녹화로 확인된 버튼 이름·클래스
(btn-num, '선택', seatMainMap_seatNumber, '선택완료', '결제하기', '결제 전 확인')로 만든
tests/fixtures/cgv_booking.html 을 cgv.co.kr 주소에 끼워 넣는다. 극장·날짜·관 지정 회차 →
인원 → 좌석 → 결제 페이지까지 가는지, 녹화의 극장 클릭은 무시되는지 본다.
CGV 는 헤드리스 크롬을 막고 에이전트도 화면 크롬으로 돌므로 화면(xvfb)이 필요하다.
playwright 가 없으면 건너뛴다.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "apps", "cgvmacro", "agent"))
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="cgv-agent-browser-")  # 크롬 프로필 격리

try:
    from cgv_macro.replayer import Grabber  # noqa: E402
except ImportError:
    print("playwright 없음 — 건너뜀")
    raise SystemExit(0)

FIXTURE = open(os.path.join(ROOT, "tests", "fixtures", "cgv_booking.html"), encoding="utf-8").read()
PAY = "<html><body><h1>결제수단</h1><div>신용/체크카드</div></body></html>"
RECORDED = {"steps": [  # 다른 극장(센텀시티)에서 녹화한 흐름
    {"txt": "부산/울산(18)", "cls": ""}, {"txt": "센텀시티", "cls": ""},
    {"txt": "금 04", "cls": "dayScroll_scrollItem__IZ35T"}, {"txt": "20:00", "cls": "screenInfo_timeLink__45VfR"},
    {"txt": "2", "cls": "btn-num"}, {"txt": "선택", "cls": "cnms01520_btn"},
    {"txt": "E9", "cls": "seatMainMap_seatNumber", "seat": True},
    {"txt": "선택완료", "cls": "btn-100 fill-main"}, {"txt": "결제하기", "cls": ""}]}
WANT = ["date:월21", "show:어벤져스-둠스데이|2관[SCREENX] (리클라이너) SCREENX 2D|13:05", "person:일반2",
        "선택", "seat:F9", "seat:F10", "선택완료", "pay1", "pay2"]

FAILURES: list[str] = []


def check(label: str, got, want) -> None:
    if got == want:
        print(f"  ✓ {label}")
    else:
        print(f"  ✗ {label}: got {got!r}, want {want!r}")
        FAILURES.append(label)


def serve(route) -> None:
    body = PAY if "/payment" in route.request.url else FIXTURE
    route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)


def run(name: str, recipe: dict, screen: str) -> tuple[bool, str, str, list, str]:
    with Grabber(headless=False) as g:
        g._ctx.route("https://cgv.co.kr/**", serve)
        # 결제 페이지로 넘어가면 window 가 바뀌므로 클릭 기록을 sessionStorage 에 남긴다
        g._ctx.add_init_script("window.addEventListener('beforeunload',()=>{try{"
                               "sessionStorage.setItem('log',JSON.stringify(window.__log||[]))}catch(e){}})")
        ok, seat, msg = g.replay(recipe, day="2026-12-21", hhmm="13:05", movie="어벤져스",
                                 persons={"일반": 2}, deadline_s=90, theater="강남",
                                 theater_region="서울", screen=screen)
        log = g.page.evaluate("()=>window.__log||JSON.parse(sessionStorage.getItem('log')||'[]')")
        url = g.page.url
        g.close()
    print(f"{name}: ok={ok} seat={seat} msg={msg}")
    return ok, seat, msg, log, url


if __name__ == "__main__":
    for name, recipe in (("1) 녹화 없음 — 기본 순서", {}), ("2) 다른 극장 녹화 — 극장 클릭은 무시", RECORDED)):
        ok, seat, _msg, log, url = run(name, recipe, "2관[SCREENX] (리클라이너)")
        check("성공", ok, True)
        check("결제 페이지 도달", url.endswith("/cnm/payment"), True)
        check("빈 좌석 2석", seat, "F9, F10")
        check("누른 순서(지정 관 2관, 같은 시각 4관 아님)", log, WANT)
    print("3) 그 시각에 없는 관을 지정하면 다른 관을 누르지 않는다")
    ok, _seat, msg, log, _url = run("3)", {}, "3관 (Laser)")
    check("실패로 끝남", ok, False)
    check("회차를 누르지 않음", [x for x in log if x.startswith("show:")], [])
    check("못 찾음 안내", "못 찾음" in msg, True)
    if FAILURES:
        print(f"\n실패 {len(FAILURES)}건: {', '.join(FAILURES)}")
        raise SystemExit(1)
    print("\n전부 통과")
