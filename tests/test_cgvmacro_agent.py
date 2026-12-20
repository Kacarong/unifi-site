"""Offline regression tests for watcher lifecycle and local-agent job selection.

    /home/claude/unifi-site/.venv/bin/python tests/test_cgvmacro_agent.py

No Playwright import or browser is needed for these agent helpers.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
_TMP_BASE = os.path.expanduser("~/.tmp")
os.makedirs(_TMP_BASE, exist_ok=True)
_TMP = tempfile.mkdtemp(prefix="unifi-agent-test-", dir=_TMP_BASE)
os.environ["UNIFI_DATA_DIR"] = os.path.join(_TMP, "store")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP, "config")

from apps.cgvmacro import store, watch  # noqa: E402
from apps.cgvmacro.agent import agent  # noqa: E402

FAILURES: list[str] = []
CHECKS = 0


def check(label: str, got, want) -> None:
    global CHECKS
    CHECKS += 1
    if got == want:
        print(f"  ✓ {label}")
    else:
        print(f"  ✗ {label}: got {got!r}, want {want!r}")
        FAILURES.append(label)


def persisted_monitor() -> bool:
    with open(store.STATE_PATH, encoding="utf-8") as fh:
        return json.load(fh)["settings"]["monitor_on"]


def test_watcher() -> None:
    print("1) Resume and start/stop persist the monitor preference")
    watcher = watch.Watcher()
    threads = []
    stops = []
    entered = threading.Event()
    release = threading.Event()
    replacement_entered = threading.Event()

    def notifier():
        # Hold the original real loop alive across stop/start, deterministically.
        if not entered.is_set():
            entered.set()
            release.wait(5)
        else:
            replacement_entered.set()
        return None

    try:
        check("default monitor is off", store.get_settings()["monitor_on"], False)
        check("resume while off", watcher.resume(), False)
        check("no thread created while off", watcher._thread, None)
        check("stop while idle", watcher.stop(), False)
        check("idle stop persisted off", persisted_monitor(), False)
        store.update_settings({"monitor_on": True, "poll_interval_seconds": 3600,
                               "jitter_seconds": 0})
        with patch.object(watcher, "_notifier", side_effect=notifier):
            check("resume while on", watcher.resume(), True)
            threads.append(watcher._thread)
            stops.append(watcher._stop)
            check("original loop entered", entered.wait(2), True)
            check("resume persisted on", persisted_monitor(), True)
            check("repeated start is a no-op", watcher.start(), False)
            check("repeated start keeps thread", watcher._thread is threads[0], True)
            check("repeated start persisted on", persisted_monitor(), True)
            check("stop active watcher", watcher.stop(), True)
            check("stop persisted off", persisted_monitor(), False)
            check("resume after stop is a no-op", watcher.resume(), False)

            print("2) Immediate stop/start leaves one live real loop")
            check("old loop still alive at restart", threads[0].is_alive(), True)
            check("immediate restart", watcher.start(), True)
            threads.append(watcher._thread)
            stops.append(watcher._stop)
            check("restart persisted on", persisted_monitor(), True)
            check("fresh stop event", stops[0] is not stops[1], True)
            check("old event stays set", stops[0].is_set(), True)
            check("new event is clear", stops[1].is_set(), False)
            check("replacement loop entered", replacement_entered.wait(2), True)
            release.set()
            threads[0].join(2)
            check("old loop exits promptly", threads[0].is_alive(), False)
            check("exactly one live watcher loop",
                  [t for t in threading.enumerate() if t.name == "cgv-watcher"],
                  [threads[1]])
            check("replacement is running", watcher.running, True)
            watcher.stop()
            threads[1].join(2)
            check("replacement exits promptly", threads[1].is_alive(), False)
            check("final stop persisted off", persisted_monitor(), False)
    finally:
        release.set()
        watcher.stop()
        for stop in stops:
            stop.set()
        for thread in threads:
            thread.join(2)


def test_jobs() -> None:
    print("3) Jobs carry target selection constraints, including after reload")
    target = {"id": "target", "time_from": "12:00", "time_to": "18:00",
              "screen_type": "IMAX"}
    job = store.create_job(target, {})
    for key in ("time_from", "time_to", "screen_type"):
        check(f"job copies {key}", job[key], target[key])
    store._state = None  # Exercise the JSON on disk rather than just the cache.
    check("constraints survive reload", store.list_jobs()[0], job)
    default_job = store.create_job({"id": "minimal"}, {})
    check("missing constraints default to empty",
          [default_job[k] for k in target if k != "id"], ["", "", ""])


def showtime(time="12:00", screen="1관", fmt="IMAX", remaining=5,
             soldout=False, controlled=False):
    return SimpleNamespace(time=time, screen=screen, fmt=fmt, remaining=remaining,
                           soldout=soldout, controlled=controlled)


def test_selection() -> None:
    print("4) Agent selects an available showtime matching job constraints")
    where = {"mov_no": "MOV", "site_no": "SITE"}
    job = {"date": "2026-12-25", "time_from": "12:00", "time_to": "18:00",
           "screen_type": " imax "}
    candidates = [showtime("11:59"), showtime("18:01"), showtime(fmt="2D"),
                  showtime(soldout=True), showtime(controlled=True),
                  showtime(remaining=0), showtime(remaining=-1),
                  showtime(screen="chosen"), showtime("13:00", screen="later")]
    with patch.object(agent.cgv_api, "fetch_showtimes", return_value=candidates) as fetch:
        check("skip out-of-window, wrong format and unavailable rows",
              agent.pick_showtime(job, where), ("12:00", "chosen"))
        check("fetch uses resolved codes and compact date", fetch.call_args.args,
              ("MOV", "SITE", "20261225"))
        fetch.return_value = [showtime("18:00", screen="IMAX관", fmt="2D")]
        check("upper bound inclusive and screen name matches case-insensitively",
              agent.pick_showtime(job, where), ("18:00", "IMAX관"))
        fetch.return_value = [showtime(fmt="2D")]
        check("omitted constraints allow any available showtime",
              agent.pick_showtime({"date": job["date"]}, where), ("12:00", "1관"))
        fetch.return_value = candidates[:7]
        try:
            agent.pick_showtime(job, where)
        except RuntimeError:
            check("no matching availability raises", True, True)
        else:
            check("no matching availability raises", False, True)
        fetch.return_value = []
        try:
            agent.pick_showtime(job, where)
        except RuntimeError:
            check("empty schedule raises", True, True)
        else:
            check("empty schedule raises", False, True)

    with patch.object(agent.cgv_api, "fetch_showtimes",
                      side_effect=AssertionError("explicit showtime must not fetch")) as fetch:
        check("explicit showtime overrides constraints",
              agent.pick_showtime({**job, "showtime": {"time": "09:00", "screen": "2D관"}}, {}),
              ("09:00", "2D관"))
        check("explicit showtime without screen",
              agent.pick_showtime({"showtime": {"time": "09:00"}}, {}), ("09:00", ""))
        check("explicit showtime does not query API", fetch.call_count, 0)


def test_resolution_and_recipe() -> None:
    print("5) Resolve canonical names and fall back to theater list for region")
    job = {"movie": "alias", "movie_code": "M1", "theater_code": "S1"}
    with patch.object(agent.cgv_api, "resolve_movie", return_value=("MOV", "Movie")) as movie, \
         patch.object(agent.cgv_api, "resolve_theater", return_value=("SITE", "SITE", "")) as theater, \
         patch.object(agent.cgv_api, "list_theaters", return_value=[
             ("OTHER", "Other", "서울"), ("SITE", "CGV 센텀시티", "부산/울산")]) as theaters:
        expected = {"mov_no": "MOV", "movie": "Movie", "site_no": "SITE",
                    "theater": "CGV 센텀시티", "region": "부산/울산"}
        check("code-only theater resolves name and region", agent.resolve_job(job), expected)
        check("movie resolver receives job fields", movie.call_args.args, ("alias", "M1"))
        check("theater resolver receives code-only fields", theater.call_args.args, ("", "S1"))
        check("fallback queried once", theaters.call_count, 1)
        theaters.reset_mock()
        theater.return_value = ("SITE", "CGV 센텀시티", "부산/울산")
        check("known region preserved", agent.resolve_job(job), expected)
        check("known region skips fallback", theaters.call_count, 0)
        theater.return_value = ("UNKNOWN", "Unknown", "")
        check("unmatched theater preserves resolver result", agent.resolve_job(job),
              {**expected, "site_no": "UNKNOWN", "theater": "Unknown", "region": ""})

    print("5-1) Movie given only by code resolves to the on-screen title")
    with patch.object(agent.cgv_api, "resolve_movie", return_value=("30001943", "30001943")), \
         patch.object(agent.cgv_api, "resolve_theater", return_value=("0056", "강남", "서울")), \
         patch.object(agent.cgv_api, "list_movies", return_value=[
             ("30001790", "듄-파트 3"), ("30001943", "어벤져스-둠스데이")]):
        check("code-only movie gets real title",
              agent.resolve_job({"movie": "", "movie_code": "30001943", "theater": "강남"})["movie"],
              "어벤져스-둠스데이")

    print("6) Missing recipe returns an empty dict in isolated config directory")
    directory = agent.paths.data_dir()
    check("recipe path uses temporary XDG_CONFIG_HOME", directory,
          os.path.join(os.environ["XDG_CONFIG_HOME"], "CGV-Ticket-Watcher"))
    check("missing recipe returns empty dict", agent.load_recipe(), {})
    with open(os.path.join(directory, "recipe.json"), "w", encoding="utf-8") as fh:
        json.dump({"steps": [{"txt": "선택"}]}, fh)
    check("existing recipe still loads", agent.load_recipe(), {"steps": [{"txt": "선택"}]})


def test_run_job() -> None:
    print("7) Jobs wait for login, notify the user and preserve only successful tabs")
    job = {"id": "fake-job", "date": "2026-12-25",
           "grab": {"general": 1, "seats": " h7, H8 ", "seats_only": True}}
    where = {"movie": "Movie", "theater": "Theater", "region": "Region"}
    recipe = {"steps": []}
    for label, logged_in, login_ok, replay_ok in (
        ("login timeout", False, False, False),
        ("already logged in", True, True, True),
        ("replay failure", True, True, False),
        ("passive login succeeds", False, True, True),
    ):
        client = Mock()
        grabber = Mock()
        grabber.quick_login_check.return_value = logged_in
        grabber.wait_login_passive.return_value = login_ok
        grabber.replay.return_value = (replay_ok, "H7", "replay detail")
        browser = Mock(screen_size=(1440, 960))
        browser.new_tab.return_value = grabber
        timeline = Mock()
        timeline.attach_mock(client, "client")
        timeline.attach_mock(grabber, "grabber")
        timeline.attach_mock(browser, "browser")
        with patch.object(agent, "resolve_job", return_value=where), \
             patch.object(agent, "pick_showtime", return_value=("12:00", "IMAX")):
            agent.run_job(client, job, recipe, browser)
        check(f"{label}: fresh job tab", browser.new_tab.call_count, 1)
        check(f"{label}: login checked", grabber.quick_login_check.call_count, 1)
        notifications = [c for c in client.progress.call_args_list if c.kwargs.get("notify")]
        check(f"{label}: login notification count", len(notifications), int(not logged_in))
        check(f"{label}: passive login wait", grabber.wait_login_passive.call_args_list,
              [] if logged_in else [call(timeout_s=600)])
        if not logged_in:
            check(f"{label}: notification names site screen",
                  "CGV 화면" in notifications[0].args[1], True)
            calls = timeline.mock_calls
            check(f"{label}: notify before wait",
                  calls.index(call.client.progress(*notifications[0].args,
                              **notifications[0].kwargs)) < calls.index(
                                  call.grabber.wait_login_passive(timeout_s=600)), True)
        completed = logged_in or login_ok
        ok = completed and replay_ok
        check(f"{label}: replay count", grabber.replay.call_count, int(completed))
        check(f"{label}: finishes exactly once", client.finish.call_count, 1)
        check(f"{label}: finish outcome", client.finish.call_args.args, (job["id"], ok))
        check(f"{label}: closes only failed job tab", browser.close_tab.call_args_list,
              [] if ok else [call(grabber)])
        if not ok:
            calls = timeline.mock_calls
            finish = client.finish.call_args
            check(f"{label}: closes before finish",
                  calls.index(call.browser.close_tab(grabber)) < calls.index(
                      call.client.finish(*finish.args, **finish.kwargs)), True)
            check(f"{label}: failure detail", client.finish.call_args.kwargs["error"],
                  "replay detail" if completed else "CGV 로그인이 확인되지 않았습니다.")
        else:
            check(f"{label}: successful result", client.finish.call_args.kwargs,
                  {"result": {"seat": "H7", "showtime": "12:00", "message": "replay detail"}})
        if completed:
            replay = grabber.replay.call_args
            check(f"{label}: recipe forwarded", replay.args, (recipe,))
            check(f"{label}: replay selection", {k: v for k, v in replay.kwargs.items()
                  if k != "log"}, {"day": job["date"], "hhmm": "12:00", "movie": "Movie",
                  "persons": {"일반": 1}, "preferred": ["H7", "H8"], "only_preferred": True,
                  "theater": "Theater", "theater_region": "Region", "screen": "IMAX"})


def test_browser_tabs() -> None:
    print("8) Browser closes failed tabs but keeps its last tab")
    browser = agent.Browser(screen_size=(1440, 960))
    grabber = Mock()
    grabber._ctx.pages = [grabber.page]
    browser.close_tab(grabber)
    check("last tab kept", grabber.page.close.call_count, 0)
    grabber._ctx.pages.append(Mock())
    browser.close_tab(grabber)
    check("failed tab closed when another tab exists", grabber.page.close.call_count, 1)
    # Exercise reuse without importing Playwright or entering a real Grabber.
    grabber._ctx.pages = [Mock()]
    browser.grabber = grabber
    check("live browser recognized", browser.alive(), True)
    check("ensure reuses live grabber", browser.ensure() is grabber, True)
    page = Mock()
    grabber.new_page.return_value = page
    check("new_tab reuses grabber", browser.new_tab() is grabber, True)
    check("new_tab creates one page", grabber.new_page.call_count, 1)
    check("new page selected", grabber.page is page, True)
    check("new page brought forward", page.bring_to_front.call_count, 1)
    grabber._ctx.cookies.side_effect = RuntimeError("Chrome closed")
    check("closed browser detected", browser.alive(), False)
    browser.close()
    check("grabber closed", grabber.close.call_count, 1)
    check("closed grabber cleared", browser.grabber, None)
    check("empty browser is not alive", browser.alive(), False)

    print("9) A failed Chrome launch stops its Playwright so the next try can launch")
    # 2026-12-20 실제로 겪음: 가상 화면이 죽은 사이에 띄우다 실패한 playwright 가 남아,
    # 화면이 돌아온 뒤에도 매번 'Sync API inside the asyncio loop' 로 크롬을 못 띄웠다.
    made = []

    class FakeGrabber:
        fail = True

        def __init__(self, **kwargs):
            self.closed = 0
            self.page = Mock()
            self._ctx = Mock()
            made.append(self)

        def __enter__(self):
            if FakeGrabber.fail:
                raise RuntimeError("no display")
            return self

        def close(self):
            self.closed += 1

    browser = agent.Browser(screen_size=(1440, 960))
    with patch.dict(sys.modules, {"cgv_macro.replayer": SimpleNamespace(Grabber=FakeGrabber)}):
        try:
            browser.ensure()
            check("failed launch raises", False, True)
        except RuntimeError:
            pass
        check("failed launch closed its playwright", made[0].closed, 1)
        check("failed launch not kept", browser.grabber, None)
        FakeGrabber.fail = False
        check("next launch succeeds", browser.ensure() is made[1], True)
        check("CGV home opened after launch", made[1].page.goto.call_args.args[0], agent.Browser.HOME)


if __name__ == "__main__":
    try:
        with patch("socket.socket.connect", side_effect=AssertionError("network forbidden")), \
             patch("socket.create_connection", side_effect=AssertionError("network forbidden")):
            test_watcher()
            test_jobs()
            test_selection()
            test_resolution_and_recipe()
            test_run_job()
            test_browser_tabs()
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
    print(f"\n{CHECKS - len(FAILURES)} passed, {len(FAILURES)} failed")
    if FAILURES:
        print(f"\n실패 {len(FAILURES)}건: {', '.join(FAILURES)}")
        raise SystemExit(1)
    print("\n전부 통과")
