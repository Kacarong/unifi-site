"""cgv-macro — CGV 취소표/상영오픈 감시 + 좌석 선점.

웹에서는 감시 대상 설정과 폴링·알림을 하고, 좌석 선점은 서버의 가상 화면에 띄운
크롬(deploy/cgv-agent.service)이 맡는다. 사람은 'CGV 화면'(screen.html)으로 그 크롬을
보며 로그인·결제한다. 로컬 PC 에이전트는 예비로 남아 있다.
원본 레포: https://github.com/Kacarong/cgv-macro
"""
from server.registry import AppSpec


def _router_factory():
    from . import screen
    from .api import router
    from .watch import watcher

    screen.server_agent_token()  # 서버 에이전트가 읽을 토큰 파일을 미리 만든다

    # 서버가 재시작돼도 켜 두었던 감시는 이어서 돈다.
    watcher.resume()
    return router


SPEC = AppSpec(
    id="cgvmacro",
    name="CGV 좌석 감시",
    short_name="CGV",
    tagline="취소표·상영 오픈 감시 + 서버 크롬 좌석 선점",
    accent="#ff4a54",
    icon="🎟️",
    description="취소표·상영 오픈을 서버에서 감시하고 디스코드로 알립니다. 좌석 선점은 서버 크롬이 하고, 로그인·결제는 사이트의 CGV 화면에서 직접 합니다.",
    tags=["감시", "알림", "좌석 선점"],
    static_dir="web/static",
    router_factory=_router_factory,
    notes="로그인·결제는 앱 안의 CGV 화면에서 서버 크롬을 직접 조작합니다.",
)
