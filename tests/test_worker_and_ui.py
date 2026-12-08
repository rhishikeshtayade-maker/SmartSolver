"""Unit tests for BotWorkerThread communication and PySide6 MainWindow UI logic."""

from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLineEdit
import pytest

from smartsolver.app import create_application
from smartsolver.state import CommandType, ConnectionState, TypingMode
from smartsolver.ui.main_window import MainWindow
from smartsolver.worker import BotWorkerThread


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or create_application([])
    yield app


def _pump(app: QApplication, seconds: float = 0.15) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)


def test_worker_handles_commands_and_shuts_down_cleanly(qapp, tmp_path):
    worker = BotWorkerThread(poll_interval_s=0.01, config_file=tmp_path / "user_config.json")
    states = []
    logs = []
    worker.state_changed.connect(states.append)
    worker.log_emitted.connect(logs.append)

    worker.start()
    worker.enqueue(CommandType.LAUNCH_BROWSER)
    worker.enqueue(CommandType.UPDATE_API_KEY, api_key="AIzaSyMockKey1234567890")
    worker.enqueue(CommandType.SINGLE_SOLVE)
    worker.enqueue(CommandType.CONFIRM_SUBMIT)
    worker.enqueue(CommandType.TOGGLE_TYPING)
    _pump(qapp, 0.25)

    worker.request_shutdown()
    assert worker.wait(2000)
    _pump(qapp, 0.05)

    assert len(states) >= 4
    last = states[-1]
    assert last.browser_state == ConnectionState.DISCONNECTED  # cleaned up on shutdown
    assert any(s.browser_state == ConnectionState.CONNECTED for s in states)
    assert any(s.gemini_state == ConnectionState.CONNECTED and s.has_api_key for s in states)
    assert any(s.solved_count == 1 for s in states)
    assert any(s.typing_mode == TypingMode.LIVE for s in states)
    assert all("AIzaSyMockKey1234567890" not in entry.message for entry in logs)


def test_main_window_ui_controls_and_log_filtering(qapp, tmp_path):
    cfg_path = tmp_path / "user_config.json"
    worker = BotWorkerThread(poll_interval_s=0.01, config_file=cfg_path)
    win = MainWindow(worker=worker, config_file=cfg_path, install_native_filter=False)
    _pump(qapp, 0.1)

    # Verify initial page and navigation
    assert win._stack.currentIndex() == 0
    assert win._log_drawer.isVisibleTo(win) or not win._log_drawer.isHidden()

    # Trigger browser launch & solve via dashboard buttons
    win._dashboard._btn_launch_browser.click()
    _pump(qapp, 0.15)
    win._dashboard._btn_solve_mcq.click()
    _pump(qapp, 0.25)
    assert win._dashboard._card_solved._value.text() == "0"
    assert win._dashboard._btn_confirm_submit.isEnabled()
    win._dashboard._btn_confirm_submit.click()
    _pump(qapp, 0.15)
    assert win._dashboard._card_solved._value.text() == "1"

    # Verify API key field is masked by default and toggles cleanly
    win._switch_page(1)
    assert win._settings._input_api_key.echoMode() == QLineEdit.EchoMode.Password
    win._settings._btn_toggle_key.click()
    assert win._settings._input_api_key.echoMode() == QLineEdit.EchoMode.Normal
    win._settings._btn_toggle_key.click()
    assert win._settings._input_api_key.echoMode() == QLineEdit.EchoMode.Password

    # Submit API key and verify banner + redacted logs
    win._settings._input_api_key.setText("AIzaSySecretUiTestKey99999")
    win._settings._btn_save_key.click()
    _pump(qapp, 0.15)
    assert not win._banner.isHidden()
    assert "AIzaSySecretUiTestKey99999" not in win._logs_full.visible_text()

    # Verify Activity Logs view hides compact drawer and filters by level
    win._switch_page(2)
    assert win._log_drawer.isHidden()
    win._logs_full.set_filter("SUCCESS")
    assert "[SUCCESS]" in win._logs_full.visible_text()
    assert "[INFO]" not in win._logs_full.visible_text()

    # Clean shutdown
    win.close()
    assert not worker.isRunning()
