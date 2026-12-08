"""Comprehensive regression tests for Emergency Stop All, mode isolation, state separation, counters, worker resilience, and UI."""

from __future__ import annotations

import json
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pytest

from smartsolver.ai.gemini import GeminiClient, GeminiConfig
from smartsolver.config import DpapiSecretProtector, load_local_config, update_config_fields
from smartsolver.shortcuts import DEFAULT_SHORTCUTS, GlobalShortcutManager
from smartsolver.state import (
    AppState,
    CommandType,
    ConnectionState,
    ExecutionStatus,
    PageType,
    SolverMode,
)
from smartsolver.ui.main_window import MainWindow
from smartsolver.worker import BotWorkerThread


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _pump(app: QApplication, sec: float = 0.15) -> None:
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


class _FakeHotkeyBackend:
    def __init__(self) -> None:
        self.registered: dict[int, str] = {}

    def register(self, hotkey_id: int, combo: str) -> tuple[bool, str]:
        self.registered[hotkey_id] = combo
        return True, ""

    def unregister(self, hotkey_id: int) -> None:
        self.registered.pop(hotkey_id, None)


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


class _MockPortalTab:
    def __init__(self, page_type_str: str = "MCQ_PRACTICE") -> None:
        self.url = "https://learning.ccbp.in/question/q1"
        self.page_type_str = page_type_str
        self.submitted_count = 0
        self.clicked_options = 0
        self.closed = False

    def bring_to_front(self) -> None:
        return None

    def goto(self, url: str, wait_until: str = "domcontentloaded") -> None:
        self.url = url

    def screenshot(self, type: str = "jpeg", quality: int = 60) -> bytes:
        return b"JPEG"

    def evaluate(self, script: str, arg=None):
        if "visibilityState" in script:
            return True
        if "ProfileContainer" in script and "pipeMatch" in script:
            return "Rhishikesh | ID: N26MH01A033"
        if "hasLoginInput" in script and "hasMcqOptions" in script:
            return {"hasProfile": True, "hasPracticeAction": True, "hasPortalControls": True}
        if "isExplicitMcqHeader" in script and "hasWritableEditor" in script:
            return self.page_type_str
        if "completionPhrases" in script:
            return False
        if "data-bot-opt-id" in script and "questionTextWithBlanks" in script:
            return {
                "questionText": "Question 1 / 3: Sample?",
                "codeText": "",
                "options": [
                    {"id": 0, "text": "OptA", "rawText": "OptA", "rect": {"left": 10, "top": 10, "width": 100, "height": 30}},
                    {"id": 1, "text": "OptB", "rawText": "OptB", "rect": {"left": 10, "top": 50, "width": 100, "height": 30}},
                ],
                "blanks": [],
            }
        if "submitPresent" in script and "hasNext" in script:
            return {"supported": True, "submitPresent": True, "submitEnabled": True, "submitLabel": "submit", "hasNext": False, "nextLabel": ""}
        if "excludedWords" in script and arg == "submit":
            self.submitted_count += 1
            return "submit"
        return None


class _FakeCtx:
    def __init__(self, tab: _MockPortalTab) -> None:
        self.pages = [tab]
        self.closed = False

    def new_page(self):
        return self.pages[0]

    def close(self) -> None:
        self.closed = True


class _FakePM:
    def __init__(self, tab: _MockPortalTab) -> None:
        self._ctx = _FakeCtx(tab)
        self.chromium = self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def launch_persistent_context(self, **kwargs):
        return self._ctx


def test_emergency_stop_during_ai_prevents_submission_and_preserves_browser_and_app(qapp, tmp_path):
    tab = _MockPortalTab("MCQ_PRACTICE")
    pm = _FakePM(tab)

    def slow_transport(req, timeout=0):
        time.sleep(0.25)
        payload = {"reasoning": "ok", "type": "mcq_or_fill", "selected_option_ids": [0], "selected_option_texts": ["OptA"], "fill_values": []}
        return _FakeResponse({"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]})

    gemini = GeminiClient(GeminiConfig(api_key="MOCK", retry_sleep_s=0.0), transport=slow_transport)
    gemini.best_working_models = ["gemini-2.5-flash"]

    cfg_path = tmp_path / "user_config.json"
    backend = _FakeHotkeyBackend()
    mgr = GlobalShortcutManager(backend=backend)
    worker = BotWorkerThread(
        poll_interval_s=0.01,
        use_mock_browser=False,
        gemini_client=gemini,
        playwright_factory=lambda: pm,
        config_file=cfg_path,
    )
    win = MainWindow(worker=worker, shortcut_manager=mgr, config_file=cfg_path, install_native_filter=False)
    worker.enqueue(CommandType.LAUNCH_BROWSER)
    _pump(qapp, 0.15)

    # Start Auto MCQ and trigger global Stop All hotkey while AI call is in flight
    worker.enqueue(CommandType.START_AUTO_MCQ)
    _pump(qapp, 0.05)
    stop_id = mgr._registered_ids["stop_all_automation"]
    assert mgr.dispatch_hotkey_id(stop_id) is True
    # Also enqueue a CONFIRM_SUBMIT after Stop All? No, enqueue before Stop All or test second stop is harmless:
    assert mgr.dispatch_hotkey_id(stop_id) is True
    _pump(qapp, 0.35)

    assert tab.submitted_count == 0
    assert worker.current_state.auto_mcq_running is False
    assert worker.current_state.solver_mode == SolverMode.IDLE
    assert worker.current_state.execution_status == ExecutionStatus.STOPPED
    assert worker.current_state.solved_count == 0
    assert pm._ctx.closed is False  # Browser preserved
    assert win.isVisible() or not win._quit_btn.text().endswith("ERROR")  # App still alive

    win.close()
    assert not worker.isRunning()


def test_stop_all_drains_queued_confirm_submit_and_shortcuts_persist_across_restart(qapp, tmp_path):
    cfg_path = tmp_path / "user_config.json"
    protector = DpapiSecretProtector() if os.name == "nt" else None
    update_config_fields(cfg_path, protector=protector, api_key="AIzaSyTestSecretKey12345")

    mgr1 = GlobalShortcutManager(backend=_FakeHotkeyBackend())
    win1 = MainWindow(
        worker=BotWorkerThread(poll_interval_s=0.01, config_file=cfg_path, secret_protector=protector),
        shortcut_manager=mgr1,
        config_file=cfg_path,
        install_native_filter=False,
        secret_protector=protector,
    )
    win1._on_shortcut_customized("stop_all_automation", "Ctrl+Alt+X")
    win1._on_shortcut_customized("stop_auto_mcq", "Ctrl+Alt+V")
    assert "Ctrl+Alt+X" in win1._dashboard._btn_stop_all.text()
    assert "Ctrl+Alt+V" in win1._dashboard._btn_stop_auto_mcq.text()
    win1.close()

    # Restart simulation: verify customized Stop shortcuts and encrypted API key are restored
    reloaded = load_local_config(config_file=cfg_path, protector=protector)
    assert reloaded.shortcuts["stop_all_automation"] == "Ctrl+Alt+X"
    assert reloaded.shortcuts["stop_auto_mcq"] == "Ctrl+Alt+V"
    assert reloaded.api_key == "AIzaSyTestSecretKey12345"

    # Verify Stop All drains queued CONFIRM_SUBMIT
    worker2 = BotWorkerThread(poll_interval_s=0.01, config_file=cfg_path, secret_protector=protector)
    worker2.start()
    worker2.enqueue(CommandType.SOLVE_MCQ)
    worker2.enqueue(CommandType.CONFIRM_SUBMIT)
    worker2.enqueue(CommandType.STOP_ALL_AUTOMATION, reason="Emergency stop")
    _pump(qapp, 0.25)

    assert worker2.current_state.solved_count == 0
    assert worker2.current_state.pending_submit is False
    assert worker2.current_state.execution_status == ExecutionStatus.STOPPED
    worker2.request_shutdown()
    assert worker2.wait(2000)


def test_mode_isolation_and_ui_updates_on_page_type_change(qapp, tmp_path):
    coding_tab = _MockPortalTab("CODING_PRACTICE")
    pm = _FakePM(coding_tab)
    worker = BotWorkerThread(
        poll_interval_s=0.01,
        use_mock_browser=False,
        playwright_factory=lambda: pm,
        config_file=tmp_path / "cfg.json",
    )
    win = MainWindow(
        worker=worker,
        shortcut_manager=GlobalShortcutManager(backend=_FakeHotkeyBackend()),
        config_file=tmp_path / "cfg.json",
        install_native_filter=False,
    )
    worker.enqueue(CommandType.LAUNCH_BROWSER)
    _pump(qapp, 0.3)

    # On Coding page, MCQ buttons are disabled and SOLVE_MCQ is refused
    assert win._dashboard._lbl_page_type.text() == f"Page: {PageType.CODING_PRACTICE.value}"
    assert not win._dashboard._btn_solve_mcq.isEnabled()
    assert not win._dashboard._btn_start_auto_mcq.isEnabled()
    assert win._dashboard._btn_solve_coding.isEnabled()

    worker.enqueue(CommandType.SOLVE_MCQ)
    _pump(qapp, 0.15)
    assert worker.current_state.execution_status == ExecutionStatus.ERROR
    assert "not MCQ Practice" in worker.current_state.mcq_error_reason
    assert worker.current_state.failed_operations_count == 1

    # Switch to MCQ page -> refresh updates UI, Coding button disabled and SOLVE_CODING refused
    coding_tab.page_type_str = "MCQ_PRACTICE"
    worker.enqueue(CommandType.REFRESH_PORTAL_STATUS)
    _pump(qapp, 0.15)
    assert win._dashboard._lbl_page_type.text() == f"Page: {PageType.MCQ_PRACTICE.value}"
    assert win._dashboard._btn_solve_mcq.isEnabled()
    assert not win._dashboard._btn_solve_coding.isEnabled()

    worker.enqueue(CommandType.SOLVE_CODING)
    _pump(qapp, 0.15)
    assert worker.current_state.execution_status == ExecutionStatus.ERROR
    assert "not Coding Practice" in worker.current_state.coding_error_reason

    win.close()
    assert not worker.isRunning()


def test_coding_testcase_never_leaks_into_mcq_feedback_and_worker_survives_exception(qapp, tmp_path):
    cfg_path = tmp_path / "cfg.json"
    worker = BotWorkerThread(poll_interval_s=0.01, use_mock_browser=True, config_file=cfg_path)
    win = MainWindow(
        worker=worker,
        shortcut_manager=GlobalShortcutManager(backend=_FakeHotkeyBackend()),
        config_file=cfg_path,
        install_native_filter=False,
    )

    coding_state = AppState(
        browser_state=ConnectionState.CONNECTED,
        page_type=PageType.CODING_PRACTICE,
        mcq_selection_result="[0] Choice A",
        mcq_submission_result="Submitted",
        coding_generation_result="Generated",
        coding_editor_result="Injected",
        coding_testcase_result="Testcase Case 1 Case 2 Input 1",
        coding_submission_result="Awaiting Confirm & Submit",
    )
    win._dashboard.apply_state(coding_state)
    assert "Testcase Case 1" not in win._dashboard._lbl_selection_result.text()
    assert "Testcase Case 1" in win._dashboard._lbl_submission_result.text()

    # Worker exception in one command does not kill the worker thread
    orig_handle = worker._handle_command
    called = {"boom": False}

    def flaky_handle(cmd):
        if cmd.command == CommandType.TOGGLE_TYPING and not called["boom"]:
            called["boom"] = True
            raise RuntimeError("dictionary changed size during iteration")
        return orig_handle(cmd)

    worker._handle_command = flaky_handle
    worker.enqueue(CommandType.TOGGLE_TYPING)
    worker.enqueue(CommandType.SET_MCQ_MODE, mcq_mode="Auto MCQ")
    _pump(qapp, 0.2)

    assert "dictionary changed size during iteration" in worker.current_state.last_error_reason
    assert worker.isRunning()  # Still alive!
    assert "dictionary changed size during iteration" in win._logs_compact.visible_text()

    win.close()
    assert not worker.isRunning()
