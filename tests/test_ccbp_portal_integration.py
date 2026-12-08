from __future__ import annotations

import importlib.util
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from smartsolver.browser.portal import (
    check_browser_environment,
    detect_page_type,
    inspect_portal_status,
    is_ccbp_portal_url,
    launch_browser_session,
)
from smartsolver.state import ConnectionState, PageType
from smartsolver.ui.dashboard_view import DashboardView
from smartsolver.worker import BotWorkerThread


def test_is_ccbp_portal_url_hostname_detection() -> None:
    assert is_ccbp_portal_url("https://learning.ccbp.in/") is True
    assert is_ccbp_portal_url("https://accounts.ccbp.in/login") is True
    assert is_ccbp_portal_url("https://portal.ccbp.in/course") is True
    assert is_ccbp_portal_url("https://evil.example.com/") is False
    assert is_ccbp_portal_url("ftp://learning.ccbp.in/") is False
    assert is_ccbp_portal_url("") is False


def test_check_browser_environment_missing_playwright(monkeypatch) -> None:
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    ok, msg = check_browser_environment()
    assert ok is False
    assert "Playwright is not installed" in msg
    assert "Install SmartSolver.bat" in msg


def test_launch_browser_session_navigation_warning_preserves_context() -> None:
    class _FakePage:
        url = "about:blank"

        def goto(self, url: str, wait_until: str | None = None, timeout: int | None = None) -> None:
            raise TimeoutError("net::ERR_TIMED_OUT")

    class _FakeCtx:
        pages = [_FakePage()]

        def close(self) -> None:
            pass

    fake_pw = SimpleNamespace(
        chromium=SimpleNamespace(launch_persistent_context=lambda **kwargs: _FakeCtx())
    )
    ctx, ch, warn = launch_browser_session(fake_pw, "C:/temp/prof", channels=("chrome", "msedge"))
    assert ctx is not None
    assert ch == "chrome"
    assert "navigation warning" in warn.lower()


def test_launch_browser_session_all_channels_fail_reports_chromium_guidance() -> None:
    def _fail(**kwargs):
        raise RuntimeError("Executable doesn't exist at ms-playwright/chromium")

    fake_pw = SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=_fail))
    ctx, ch, err = launch_browser_session(fake_pw, "C:/temp/prof", channels=("chrome", "msedge", None))
    assert ctx is None
    assert ch == ""
    assert "playwright install chromium" in err.lower()


def test_worker_browser_launch_error_updates_ui_and_keeps_retry_enabled() -> None:
    app = QApplication.instance() or QApplication(["test"])
    assert app is not None

    def _failing_factory():
        raise RuntimeError("Simulated Playwright failure")

    worker = BotWorkerThread(use_mock_browser=False, playwright_factory=_failing_factory)
    notifs: list[tuple[str, str, str]] = []
    worker.notification_emitted.connect(lambda lvl, title, msg: notifs.append((lvl, title, msg)))
    worker._handle_launch_browser()

    assert worker._state.browser_state == ConnectionState.ERROR
    assert "Simulated Playwright failure" in worker._state.last_error_reason
    assert len(notifs) == 1
    assert notifs[0][0] == "ERROR"

    dash = DashboardView()
    dash.apply_state(worker._state)
    assert dash._btn_launch_browser.isEnabled() is True


def test_ccbp_portal_page_detection_login_dashboard_mcq_coding() -> None:
    class _MockTab:
        def __init__(self, url: str, auth_info: dict, page_type_raw: str, ident: str = "") -> None:
            self.url = url
            self._auth_info = auth_info
            self._page_type_raw = page_type_raw
            self._ident = ident

        def evaluate(self, script: str):
            if "seenIds" in script:
                return self._ident
            if "isAccountsHost" in script:
                return self._auth_info
            if "PRACTICE_COMPLETED" in script:
                return self._page_type_raw
            if "document.visibilityState" in script:
                return True
            return "MCQ"

    class _MockCtx:
        def __init__(self, tab: _MockTab) -> None:
            self.pages = [tab]

    # 1. Login page
    login_tab = _MockTab(
        "https://accounts.ccbp.in/login",
        {"hasLoginInput": True, "loginText": True, "isAccountsHost": True},
        "LOGIN",
    )
    st_login = inspect_portal_status(_MockCtx(login_tab))
    assert st_login.connected is True
    assert st_login.logged_in is False
    assert st_login.portal_state == "LOGIN_PAGE"
    assert st_login.page_type == PageType.LOGIN

    # 2. Logged-in Dashboard
    dash_tab = _MockTab(
        "https://learning.ccbp.in/",
        {"hasProfile": True, "isDashboard": True},
        "PORTAL_DASHBOARD",
        ident="Student Name | ID: N26MH01A010",
    )
    st_dash = inspect_portal_status(_MockCtx(dash_tab))
    assert st_dash.logged_in is True
    assert st_dash.portal_state == "AUTHENTICATED"
    assert st_dash.page_type == PageType.PORTAL_DASHBOARD
    assert st_dash.nxtwave_id == "N26MH01A010"

    # 3. MCQ Practice page
    mcq_tab = _MockTab(
        "https://learning.ccbp.in/course/mcq",
        {"hasProfile": True, "hasPortalControls": True, "hasMcqOptions": True},
        "MCQ_PRACTICE",
        ident="Student Name | ID: N26MH01A010",
    )
    st_mcq = inspect_portal_status(_MockCtx(mcq_tab))
    assert st_mcq.logged_in is True
    assert st_mcq.portal_state == "PRACTICE_ACTIVE"
    assert st_mcq.page_type == PageType.MCQ_PRACTICE

    # 4. Coding Practice page
    coding_tab = _MockTab(
        "https://learning.ccbp.in/course/coding",
        {"hasProfile": True, "hasPortalControls": True, "hasPracticeAction": True},
        "CODING_PRACTICE",
        ident="Student Name | ID: N26MH01A010",
    )
    st_code = inspect_portal_status(_MockCtx(coding_tab))
    assert st_code.logged_in is True
    assert st_code.portal_state == "PRACTICE_ACTIVE"
    assert st_code.page_type == PageType.CODING_PRACTICE
