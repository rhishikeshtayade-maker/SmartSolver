"""Mocked unit tests for browser DOM modules, MCQ/Coding solvers, and Playwright worker lifecycle."""

from __future__ import annotations

import json
import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pytest

from smartsolver.ai.gemini import GeminiClient, GeminiConfig
from smartsolver.browser.editor_dom import (
    get_active_editor_code,
    inject_code_into_editor,
)
from smartsolver.browser.mcq_dom import (
    find_ids_by_text,
    fix_option_ids,
    normalize_for_match,
)
from smartsolver.browser.portal import (
    close_browser_session,
    detect_page_mode,
    get_active_tab,
    inspect_portal_status,
    launch_browser_session,
)
from smartsolver.solvers.coding import solve_coding_question
from smartsolver.solvers.mcq import solve_mcq_or_fill_blank
from smartsolver.state import CommandType, ConnectionState
from smartsolver.worker import BotWorkerThread


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


class _FakeMouse:
    def __init__(self) -> None:
        self.clicks: list[tuple[float, float]] = []

    def click(self, x: float, y: float) -> None:
        self.clicks.append((x, y))


class _FakeKeyboard:
    def __init__(self) -> None:
        self.pressed: list[str] = []
        self.inserted: list[str] = []

    def press(self, key: str) -> None:
        self.pressed.append(key)

    def insert_text(self, text: str) -> None:
        self.inserted.append(text)


class _FakeLocator:
    def __init__(self, tab: "_FakeTab", selector: str) -> None:
        self._tab = tab
        self._selector = selector
        self.first = self

    def count(self) -> int:
        return 1

    def scroll_into_view_if_needed(self, timeout: int = 1000) -> None:
        return None

    def click(self, timeout: int = 1000) -> None:
        self._tab.selected_options.add(self._selector)

    def locator(self, _sub: str) -> "_FakeLocator":
        return self


class _FakeTab:
    def __init__(self, url: str = "https://learning.ccbp.in/course", mode: str = "MCQ") -> None:
        self.url = url
        self.mode = mode
        self.mouse = _FakeMouse()
        self.keyboard = _FakeKeyboard()
        self.selected_options: set[str] = set()
        self.submitted = False
        self.injected_code = ""
        self.thread_ids: set[int] = set()

    def bring_to_front(self) -> None:
        self.thread_ids.add(threading.get_ident())

    def goto(self, url: str, wait_until: str = "domcontentloaded") -> None:
        self.thread_ids.add(threading.get_ident())
        self.url = url

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self, selector)

    def screenshot(self, type: str = "jpeg", quality: int = 60) -> bytes:
        return b"FAKE_JPEG"

    def evaluate(self, script: str, arg=None):
        self.thread_ids.add(threading.get_ident())
        if "visibilityState" in script:
            return True
        if "idMatch" in script:
            return "Suraj | ID: NXTWAVE123"
        if "isExplicitMcqHeader" in script:
            return self.mode
        if "data-bot-opt-id" in script and "questionTextWithBlanks" in script:
            return {
                "questionText": "What is 2 + 2?",
                "codeText": "",
                "options": [
                    {"id": 0, "text": "3", "rawText": "A. 3", "rect": {"left": 100, "top": 200, "width": 200, "height": 40}},
                    {"id": 1, "text": "4", "rawText": "B. 4", "rect": {"left": 100, "top": 250, "width": 200, "height": 40}},
                ],
                "blanks": [],
                "isMultiSelectHint": False,
                "hasQuestionImage": False,
            }
        if "aria-checked" in script:
            return any(sel in script for sel in self.selected_options)
        if "submitWords" in script and arg == "submit":
            self.submitted = True
            return "submit"
        if "descriptionText" in script:
            return {"description": "Write Python to print Hi", "images": [], "editorTabs": []}
        if "updatedEditor" in script:
            self.injected_code = str(arg or "")
            return {"updatedEditor": True, "calledOnChange": True}
        if "__reactFiber$" in script:
            return self.injected_code
        if "Run code" in script or "run code" in script:
            return True
        if "Write some code before running" in script:
            return False
        if "redFailedLines" in script:
            return {"done": True, "all_passed": True, "passed": 2, "failed": 0, "total": 2, "summary": "Passed 2/2"}
        return None


class _FakeContext:
    def __init__(self, tab: _FakeTab) -> None:
        self.pages = [tab]
        self.closed = False

    def new_page(self) -> _FakeTab:
        return self.pages[0]

    def close(self) -> None:
        self.closed = True


class _FakePlaywrightManager:
    def __init__(self, tab: _FakeTab) -> None:
        self._tab = tab
        self.chromium = self
        self.entered_thread: int | None = None
        self.exited_thread: int | None = None

    def __enter__(self):
        self.entered_thread = threading.get_ident()
        return self

    def __exit__(self, *args):
        self.exited_thread = threading.get_ident()
        return None

    def launch_persistent_context(self, **kwargs):
        assert kwargs.get("headless") is False  # No hidden browser activity
        return _FakeContext(self._tab)


def test_portal_launch_status_and_close():
    tab = _FakeTab()
    pm = _FakePlaywrightManager(tab)
    ctx, ch, err = launch_browser_session(pm, "mock_profile")
    assert ctx is not None and err == "" and ch == "chrome"

    status = inspect_portal_status(ctx, channel=ch)
    assert status.connected is True
    assert status.logged_in is True
    assert "NXTWAVE123" in status.portal_identity
    assert detect_page_mode(get_active_tab(ctx)) == "MCQ"

    close_browser_session(ctx)
    assert ctx.closed is True
    assert inspect_portal_status(None).connected is False


def test_mcq_helpers_and_solver_without_auto_submit():
    assert normalize_for_match("A.  `Hello` ") == "hello"
    assert fix_option_ids([1, 2], 4) == [1, 2]
    assert fix_option_ids([4], 4) == [3]  # 1-based auto-correction
    opts = [{"id": 0, "text": "3"}, {"id": 1, "text": "4"}]
    assert find_ids_by_text(["4"], opts) == [1]

    def transport(req, timeout):
        return _FakeResponse(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "reasoning": "2 + 2 = 4",
                                            "type": "mcq_or_fill",
                                            "selected_option_ids": [1],
                                            "selected_option_texts": ["4"],
                                            "fill_values": [],
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ]
            }
        )

    gemini = GeminiClient(GeminiConfig(api_key="MOCK", retry_sleep_s=0.0), transport=transport)
    gemini.best_working_models = ["gemini-2.5-flash"]
    tab = _FakeTab(mode="MCQ")

    res = solve_mcq_or_fill_blank(tab, gemini, confirm_submit=False)
    assert res.ok is True
    assert res.selected_ids == [1]
    assert res.submitted is False
    assert res.pending_confirmation is True
    assert tab.submitted is False  # Never auto-submits!


def test_editor_injection_uses_api_no_clipboard_and_coding_solver():
    tab = _FakeTab(mode="CODING")
    ok = inject_code_into_editor(tab, "print('Hi')")
    assert ok is True
    assert get_active_editor_code(tab) == "print('Hi')"
    assert "Control+v" not in tab.keyboard.pressed
    assert "Control+V" not in tab.keyboard.pressed

    def transport(req, timeout):
        return _FakeResponse(
            {"candidates": [{"content": {"parts": [{"text": "<SINGLE_CODE>print('Hi')</SINGLE_CODE>"}]}}]}
        )

    gemini = GeminiClient(GeminiConfig(api_key="MOCK", retry_sleep_s=0.0), transport=transport)
    gemini.best_working_models = ["gemini-2.5-flash"]

    res = solve_coding_question(tab, gemini, confirm_submit=False)
    assert res.ok is True
    assert res.all_passed is True
    assert res.passed == 2
    assert res.submitted is False
    assert res.pending_confirmation is True
    assert tab.submitted is False


def test_solver_handles_timeouts_and_disconnected_tab():
    def timeout_transport(req, timeout):
        raise TimeoutError("Timed out")

    gemini = GeminiClient(GeminiConfig(api_key="MOCK", retry_sleep_s=0.0), transport=timeout_transport)
    gemini.best_working_models = ["gemini-2.5-flash"]

    assert solve_mcq_or_fill_blank(None, gemini).ok is False
    assert solve_coding_question(None, gemini).ok is False

    res_mcq = solve_mcq_or_fill_blank(_FakeTab(mode="MCQ"), gemini)
    assert res_mcq.ok is False
    assert "TimeoutError" in res_mcq.error

    res_code = solve_coding_question(_FakeTab(mode="CODING"), gemini)
    assert res_code.ok is False
    assert "TimeoutError" in res_code.error


def test_worker_thread_runs_playwright_on_single_thread_with_confirm_submit(tmp_path):
    app = QApplication.instance() or QApplication([])
    tab = _FakeTab(mode="MCQ")
    pm = _FakePlaywrightManager(tab)

    def transport(req, timeout):
        if "/models?" in req.full_url:
            return _FakeResponse(
                {"models": [{"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]}]}
            )
        return _FakeResponse(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": '{"reasoning":"2+2=4","type":"mcq","selected_option_ids":[1],"selected_option_texts":["4"],"fill_values":[]}'
                                }
                            ]
                        }
                    }
                ]
            }
        )

    gemini = GeminiClient(GeminiConfig(api_key="", retry_sleep_s=0.0), transport=transport)
    worker = BotWorkerThread(
        poll_interval_s=0.01,
        use_mock_browser=False,
        gemini_client=gemini,
        playwright_factory=lambda: pm,
        config_file=tmp_path / "user_config.json",
    )
    states = []
    worker.state_changed.connect(states.append)
    worker.start()

    def pump(sec=0.15):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    worker.enqueue(CommandType.UPDATE_API_KEY, api_key="MOCK_KEY")
    worker.enqueue(CommandType.LAUNCH_BROWSER)
    worker.enqueue(CommandType.SINGLE_SOLVE)
    pump(0.25)

    assert tab.submitted is False
    assert any(s.pending_submit for s in states)

    # Explicit user confirmation submits the answer
    worker.enqueue(CommandType.CONFIRM_SUBMIT)
    pump(0.15)
    assert tab.submitted is True

    worker.enqueue(CommandType.CLOSE_BROWSER)
    pump(0.1)
    worker.request_shutdown()
    assert worker.wait(2000)
    pump(0.05)

    # Verify Playwright enter, tab operations, and exit all happened on the exact same worker thread
    assert pm.entered_thread is not None
    assert pm.exited_thread == pm.entered_thread
    assert tab.thread_ids == {pm.entered_thread}
    assert states[-1].browser_state == ConnectionState.DISCONNECTED
