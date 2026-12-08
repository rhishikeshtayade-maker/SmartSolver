"""Tests for Single MCQ mode, Auto MCQ workflow, duplicate-submit protection, and UI status."""

from __future__ import annotations

import json
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pytest

from smartsolver.ai.gemini import GeminiClient, GeminiConfig
from smartsolver.shortcuts import GlobalShortcutManager
from smartsolver.state import CommandType, ExecutionStatus, McqMode
from smartsolver.ui.main_window import MainWindow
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
    def click(self, x: float, y: float) -> None:
        return None


class _FakeKeyboard:
    def press(self, key: str) -> None:
        return None

    def insert_text(self, text: str) -> None:
        return None


class _FakeLocator:
    def __init__(self, tab: "_MultiQuestionTab", selector: str) -> None:
        self._tab = tab
        self._selector = selector
        self.first = self

    def count(self) -> int:
        return 1

    def scroll_into_view_if_needed(self, timeout: int = 1000) -> None:
        return None

    def click(self, timeout: int = 1000) -> None:
        if not self._tab.fail_selection:
            self._tab.selected_for_q.add(self._tab.q_index)
            self._tab.selected_opt_selectors.setdefault(self._tab.q_index, set()).add(self._selector)

    def locator(self, _sub: str) -> "_FakeLocator":
        return self


class _MultiQuestionTab:
    """Simulates a multi-question CCBP MCQ portal session."""

    def __init__(self, questions: list[dict], fail_selection: bool = False, delay_advance: bool = False) -> None:
        self.url = "https://learning.ccbp.in/mcq-practice"
        self.questions = questions
        self.q_index = 0
        self.completed = False
        self.fail_selection = fail_selection
        self.delay_advance = delay_advance
        self.submitted_questions: list[int] = []
        self.selected_for_q: set[int] = set()
        self.selected_opt_selectors: dict[int, set[str]] = {}
        self.mouse = _FakeMouse()
        self.keyboard = _FakeKeyboard()

    def bring_to_front(self) -> None:
        return None

    def goto(self, url: str, wait_until: str = "domcontentloaded") -> None:
        self.url = url

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self, selector)

    def screenshot(self, type: str = "jpeg", quality: int = 60) -> bytes:
        return b"JPEG"

    def evaluate(self, script: str, arg=None):
        if "visibilityState" in script:
            return True
        if "idMatch" in script:
            return "Suraj | ID: NXTWAVE123"
        if "isExplicitMcqHeader" in script:
            return "MCQ"
        if "completionPhrases" in script:
            return self.completed
        if "data-bot-opt-id" in script and "questionTextWithBlanks" in script:
            if self.completed or self.q_index >= len(self.questions):
                return {"questionText": "Practice Completed", "codeText": "", "options": [], "blanks": [], "isMultiSelectHint": False, "hasQuestionImage": False}
            return self.questions[self.q_index]
        if "aria-checked" in script:
            return (not self.fail_selection) and any(
                sel in script for sel in self.selected_opt_selectors.get(self.q_index, set())
            )
        if "submitWords" in script and arg == "submit":
            self.submitted_questions.append(self.q_index)
            if not self.delay_advance:
                self.q_index += 1
                if self.q_index >= len(self.questions):
                    self.completed = True
            return "submit"
        if "submitWords" in script and arg == "next":
            if self.delay_advance:
                self.q_index += 1
                if self.q_index >= len(self.questions):
                    self.completed = True
            return "next"
        return None


class _FakeContext:
    def __init__(self, tab: _MultiQuestionTab) -> None:
        self.pages = [tab]

    def new_page(self):
        return self.pages[0]

    def close(self) -> None:
        return None


class _FakePlaywrightManager:
    def __init__(self, tab: _MultiQuestionTab) -> None:
        self._tab = tab
        self.chromium = self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def launch_persistent_context(self, **kwargs):
        return _FakeContext(self._tab)


class _FakeHotkeyBackend:
    def register(self, hotkey_id: int, combo: str) -> tuple[bool, str]:
        return True, ""

    def unregister(self, hotkey_id: int) -> None:
        return None


def _make_q(num: int, total: int, opt_a: str, opt_b: str) -> dict:
    return {
        "questionText": f"Question {num} / {total}: Sample question {num}?",
        "codeText": "",
        "options": [
            {"id": 0, "text": opt_a, "rawText": opt_a, "rect": {"left": 100, "top": 200, "width": 200, "height": 40}},
            {"id": 1, "text": opt_b, "rawText": opt_b, "rect": {"left": 100, "top": 250, "width": 200, "height": 40}},
        ],
        "blanks": [],
        "isMultiSelectHint": False,
        "hasQuestionImage": False,
    }


def _mock_gemini() -> GeminiClient:
    def transport(req, timeout):
        return _FakeResponse(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": '{"reasoning":"Option 0 is correct","type":"mcq","selected_option_ids":[0],"selected_option_texts":[],"fill_values":[]}'
                                }
                            ]
                        }
                    }
                ]
            }
        )

    client = GeminiClient(GeminiConfig(api_key="MOCK", retry_sleep_s=0.0), transport=transport)
    client.best_working_models = ["gemini-2.5-flash"]
    return client


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _pump(app: QApplication, sec: float = 0.15) -> None:
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def _pump_until(app: QApplication, predicate, timeout_s: float = 4.0) -> None:
    end = time.time() + timeout_s
    while time.time() < end:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.01)


def test_single_mcq_solves_without_auto_submit_and_waits_for_confirm(qapp, tmp_path):
    questions = [_make_q(1, 2, "Ans1", "Wrong1"), _make_q(2, 2, "Ans2", "Wrong2")]
    tab = _MultiQuestionTab(questions)
    pm = _FakePlaywrightManager(tab)
    worker = BotWorkerThread(
        poll_interval_s=0.01,
        use_mock_browser=False,
        gemini_client=_mock_gemini(),
        playwright_factory=lambda: pm,
        config_file=tmp_path / "cfg.json",
    )
    states = []
    worker.state_changed.connect(states.append)
    worker.start()

    worker.enqueue(CommandType.LAUNCH_BROWSER)
    worker.enqueue(CommandType.SOLVE_MCQ)
    _pump(qapp, 0.25)

    assert tab.submitted_questions == []
    assert tab.q_index == 0
    assert worker.current_state.pending_submit is True
    assert worker.current_state.execution_status == ExecutionStatus.ANSWER_SELECTED
    assert worker.current_state.current_question_number == "1 / 2"

    # Manual confirmation submits only Q1
    worker.enqueue(CommandType.CONFIRM_SUBMIT)
    _pump(qapp, 0.15)
    assert tab.submitted_questions == [0]
    assert worker.current_state.pending_submit is False
    assert worker.current_state.execution_status == ExecutionStatus.COMPLETED

    worker.request_shutdown()
    assert worker.wait(2000)


def test_auto_mcq_solves_submits_waits_for_next_and_completes_without_duplicates(qapp, tmp_path):
    questions = [_make_q(1, 2, "Ans1", "Wrong1"), _make_q(2, 2, "Ans2", "Wrong2")]
    tab = _MultiQuestionTab(questions, delay_advance=True)
    pm = _FakePlaywrightManager(tab)
    worker = BotWorkerThread(
        poll_interval_s=0.01,
        use_mock_browser=False,
        gemini_client=_mock_gemini(),
        playwright_factory=lambda: pm,
        config_file=tmp_path / "cfg.json",
        transition_timeout_s=2.0,
        transition_poll_s=0.02,
    )
    statuses = []
    worker.state_changed.connect(lambda s: statuses.append(s.execution_status))
    worker.start()

    worker.enqueue(CommandType.LAUNCH_BROWSER)
    worker.enqueue(CommandType.START_AUTO_MCQ)
    _pump_until(
        qapp,
        lambda: (
            not worker.current_state.auto_mcq_running
            and worker.current_state.execution_status in (ExecutionStatus.COMPLETED, ExecutionStatus.ERROR)
        ),
        timeout_s=5.0,
    )
    _pump(qapp, 0.05)

    assert tab.submitted_questions == [0, 1]  # Each question submitted exactly once
    assert worker.current_state.solved_count == 2
    assert worker.current_state.execution_status == ExecutionStatus.COMPLETED
    assert ExecutionStatus.ANALYZING in statuses
    assert ExecutionStatus.ANSWER_SELECTED in statuses
    assert ExecutionStatus.SUBMITTING in statuses
    assert ExecutionStatus.WAITING_FOR_NEXT in statuses
    assert ExecutionStatus.ANALYZING_NEXT in statuses
    assert ExecutionStatus.COMPLETED in statuses

    worker.request_shutdown()
    assert worker.wait(2000)


def test_auto_mcq_stops_when_requested(qapp, tmp_path):
    questions = [_make_q(i, 5, f"A{i}", f"B{i}") for i in range(1, 6)]
    tab = _MultiQuestionTab(questions, delay_advance=True)
    pm = _FakePlaywrightManager(tab)
    worker = BotWorkerThread(
        poll_interval_s=0.01,
        use_mock_browser=False,
        gemini_client=_mock_gemini(),
        playwright_factory=lambda: pm,
        config_file=tmp_path / "cfg.json",
        transition_timeout_s=5.0,
        transition_poll_s=0.05,
    )
    worker.start()
    worker.enqueue(CommandType.LAUNCH_BROWSER)
    worker.enqueue(CommandType.START_AUTO_MCQ)
    _pump(qapp, 0.2)

    worker.enqueue(CommandType.STOP_AUTO_MCQ)
    _pump(qapp, 0.25)

    assert worker.current_state.auto_mcq_running is False
    assert len(tab.submitted_questions) < 5

    worker.request_shutdown()
    assert worker.wait(2000)


def test_failed_answer_selection_prevents_submission(qapp, tmp_path):
    questions = [_make_q(1, 2, "Ans1", "Wrong1")]
    tab = _MultiQuestionTab(questions, fail_selection=True)
    pm = _FakePlaywrightManager(tab)
    worker = BotWorkerThread(
        poll_interval_s=0.01,
        use_mock_browser=False,
        gemini_client=_mock_gemini(),
        playwright_factory=lambda: pm,
        config_file=tmp_path / "cfg.json",
    )
    worker.start()
    worker.enqueue(CommandType.LAUNCH_BROWSER)
    worker.enqueue(CommandType.START_AUTO_MCQ)
    _pump_until(
        qapp,
        lambda: (
            not worker.current_state.auto_mcq_running
            and worker.current_state.execution_status in (ExecutionStatus.COMPLETED, ExecutionStatus.ERROR)
        ),
        timeout_s=4.0,
    )

    assert tab.submitted_questions == []
    assert worker.current_state.auto_mcq_running is False
    assert worker.current_state.execution_status == ExecutionStatus.ERROR

    worker.request_shutdown()
    assert worker.wait(2000)


def test_dashboard_mode_selector_confirmation_and_immediate_feedback(qapp, tmp_path):
    cfg_path = tmp_path / "user_config.json"
    worker = BotWorkerThread(poll_interval_s=0.01, use_mock_browser=True, config_file=cfg_path)
    win = MainWindow(
        worker=worker,
        shortcut_manager=GlobalShortcutManager(backend=_FakeHotkeyBackend()),
        config_file=cfg_path,
        install_native_filter=False,
    )
    _pump(qapp, 0.1)

    # Single MCQ mode default visibility
    assert win._dashboard._btn_solve_mcq.isVisibleTo(win) or not win._dashboard._btn_solve_mcq.isHidden()
    assert win._dashboard._btn_confirm_submit.isVisibleTo(win) or not win._dashboard._btn_confirm_submit.isHidden()
    assert win._dashboard._btn_start_auto_mcq.isHidden()
    assert win._dashboard._btn_stop_auto_mcq.isHidden()

    # Clicking Solve Current MCQ gives immediate feedback
    win._dashboard._btn_solve_mcq.click()
    assert win._dashboard._exec_pill.text() == ExecutionStatus.ANALYZING.value
    assert win._dashboard._btn_solve_mcq.text() == "Analyzing..."
    _pump(qapp, 0.2)
    assert win._dashboard._exec_pill.text() == ExecutionStatus.ANSWER_SELECTED.value
    assert win._dashboard._btn_confirm_submit.isEnabled() is True

    # Switching to Auto MCQ swaps visible buttons
    win._dashboard._btn_mode_auto.click()
    _pump(qapp, 0.1)
    assert win._dashboard._btn_start_auto_mcq.isVisibleTo(win) or not win._dashboard._btn_start_auto_mcq.isHidden()
    assert win._dashboard._btn_stop_auto_mcq.isVisibleTo(win) or not win._dashboard._btn_stop_auto_mcq.isHidden()
    assert win._dashboard._btn_solve_mcq.isHidden()

    # Declining Auto MCQ confirmation dialog prevents starting
    win._ask_auto_mcq_confirmation = lambda: False
    win._dashboard._btn_start_auto_mcq.click()
    _pump(qapp, 0.1)
    assert worker.current_state.auto_mcq_running is False

    # Accepting Auto MCQ confirmation dialog runs mock Auto MCQ to COMPLETED
    win._ask_auto_mcq_confirmation = lambda: True
    win._dashboard._btn_start_auto_mcq.click()
    _pump(qapp, 0.35)
    assert worker.current_state.execution_status == ExecutionStatus.COMPLETED

    win.close()
    assert not worker.isRunning()
