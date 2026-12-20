# CGV 선점 에이전트

좌석 선점은 기본으로 **서버(.9)의 크롬**이 합니다. 서버에 가상 화면(Xvnc)을 띄우고
그 위에 화면이 있는 크롬을 켜 둡니다. 사람은 사이트의 **CGV 화면**(`/apps/cgvmacro/screen.html`)
에서 그 크롬을 실시간으로 보고 클릭·입력합니다(로그인, 자동입력 방지문자, 결제).

```
[통합 사이트 서버]  CGV API 폴링 → 취소표 감지 → 디스코드 알림
        │                                   └─ 선점 작업(job) 큐에 적재
        ▼  (에이전트가 3초마다 가져감)
[서버 크롬 에이전트]  새 탭 → 로그인 확인 → 극장·날짜·회차 → 인원·좌석 → 결제창에서 정지
        │  로그인이 필요하거나 좌석을 잡으면 디스코드로 'CGV 화면' 링크를 보냄
        ▼
[사이트 CGV 화면]   noVNC ─ 웹소켓(/api/cgvmacro/screen/ws, 로그인 필요) ─ Xvnc 유닉스 소켓
```

## 서버에 설치

```
~/unifi-site/.venv/bin/pip install playwright     # 크롬은 /usr/bin/google-chrome 을 씀
cp deploy/cgv-screen.service deploy/cgv-agent.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now cgv-screen cgv-agent
```

- 가상 화면 `:57` (1440x960), VNC 는 `data/cgvmacro/screen.sock` 유닉스 소켓만 엽니다(TCP 없음).
- 서버 에이전트는 `data/cgvmacro/server_agent_token` 으로 인증합니다(사이트가 처음 뜰 때 만듦).
  설정 화면의 에이전트 토큰은 PC 에이전트용이라 바꿔도 서버 에이전트에는 영향이 없습니다.
- 크롬 프로필(로그인 유지)은 `~/.config/CGV-Ticket-Watcher/chrome-profile`.
- 휴대폰 키보드나 한글처럼 화면에 바로 안 들어가는 글자는 CGV 화면의 **글자 입력**으로 보냅니다.

# PC 에이전트 (예비)

서버 크롬 대신(또는 함께) 내 PC 의 크롬으로도 돌릴 수 있습니다. 둘 다 켜 두면 먼저 가져간 쪽이 처리합니다.

## 준비

1. 파이썬 3.10+ 과 크롬 설치
2. 의존성 설치
   ```
   pip install -r requirements.txt
   playwright install chromium
   ```
3. 녹화는 필요 없습니다. 극장·날짜·회차는 작업 내용대로 에이전트가 직접 고르고,
   그다음은 인원 → `선택` → 좌석 → `선택완료` → `결제하기` 순서로 누릅니다.
   원본 [cgv-macro](https://github.com/Kacarong/cgv-macro) GUI 로 녹화한
   `%APPDATA%\CGV-Ticket-Watcher\recipe.json` 이 있으면 회차 다음 단계에만 그 녹화를 씁니다.

## 실행

```
python agent.py --server http://192.168.10.9:8000
```

통합 사이트 설정에서 **에이전트 토큰**을 지정했다면 함께 넘깁니다.

```
python agent.py --server http://192.168.10.9:8000 --token 내토큰
```

실행해 두면 웹의 `CGV 좌석 감시 → 감시 상태` 에 "로컬 에이전트 연결됨" 으로 표시됩니다.

## 동작

- 웹에서 **지금 선점** 버튼을 누르거나, 감시 대상에 **자동 선점**을 켜 두면 작업이 생깁니다.
- 처음 한 번은 열린 크롬에서 CGV 로그인을 직접 해 주세요(자동입력 방지문자가 있어 자동 로그인은 안 됩니다).
  로그인은 크롬 프로필에 남아서 다음부터는 바로 진행합니다.
- 에이전트가 작업을 가져가면 크롬 창이 열리고, 작업의 극장·날짜·회차로 들어가 좌석을 잡은 뒤
  **결제 수단 선택 화면에서 멈춥니다.** 실제 결제는 직접 하세요.
- 진행 상황과 결과는 웹의 `선점 작업` 목록에 실시간으로 표시됩니다.

## 참고

`cgv_macro/` 폴더는 원본 cgv-macro 패키지에 극장·날짜·회차 직접 선택을 더한 것입니다.
CGV UI 가 바뀌면 `cgv_macro/replayer.py` 의 셀렉터만 고치면 됩니다.
CGV 는 헤드리스 크롬 접속을 막으므로(‘비정상적으로 접속’ 화면) 에이전트는 화면에 뜨는 크롬으로만 돕니다.
