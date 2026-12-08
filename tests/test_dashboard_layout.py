"""Regression tests for Dashboard layout geometry, non-overlap, and Stop All stability."""

from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication
import pytest

from smartsolver.shortcuts import GlobalShortcutManager
from smartsolver.state import (
    AppState,
    ConnectionState,
    ExecutionStatus,
    McqMode,
    PageType,
    SolverMode,
)
from smartsolver.ui.main_window import MainWindow
from smartsolver.worker import BotWorkerThread


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _pump(app: QApplication, sec: float = 0.08) -> None:
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


class _FakeHotkeyBackend:
    def register(self, hotkey_id: int, combo: str) -> tuple[bool, str]:
        return True, ""

    def unregister(self, hotkey_id: int) -> None:
        return None


def _global_rect(widget) -> QRect:
    top_left = widget.mapToGlobal(widget.rect().topLeft())
    return QRect(top_left, widget.size())


def _assert_no_overlap(widgets: list) -> None:
    visible = [w for w in widgets if w.isVisible()]
    for w in visible:
        r = w.geometry()
        assert r.width() > 0 and r.height() > 0, f"Widget {w} has invalid geometry: {r}"
        if w.minimumHeight() > 0:
            assert r.height() >= w.minimumHeight(), f"Widget {w} squashed below minHeight: {r.height()} < {w.minimumHeight()}"

    for i in range(len(visible)):
        for j in range(i + 1, len(visible)):
            ra = _global_rect(visible[i])
            rb = _global_rect(visible[j])
            assert not ra.intersects(rb), f"Widgets overlap: {visible[i]} ({ra}) vs {visible[j]} ({rb})"


def _assert_dashboard_clean(win: MainWindow) -> None:
    d = win._dashboard
    _assert_no_overlap([d._exec_pill, d._lbl_page_type, d._lbl_operation, d._btn_stop_all])
    _assert_no_overlap([d._lbl_selection_result, d._lbl_submission_result, d._lbl_error_reason])
    _assert_no_overlap([d._btn_mode_single, d._btn_mode_auto])
    _assert_no_overlap([d._btn_solve_mcq, d._btn_confirm_submit, d._btn_start_auto_mcq, d._btn_stop_auto_mcq])
    _assert_no_overlap([
        d._lbl_browser_state,
        d._lbl_browser_url,
        d._btn_launch_browser,
        d._btn_close_browser,
        d._btn_solve_coding,
        d._btn_typing_mode,
    ])
    _assert_no_overlap([d._mcq_card, d._right_card])
    _assert_no_overlap([d._exec_card, d._right_card])


def test_dashboard_all_eight_states_have_no_overlap_or_clipping(qapp, tmp_path):
    cfg_path = tmp_path / "cfg.json"
    worker = BotWorkerThread(poll_interval_s=0.01, use_mock_browser=True, config_file=cfg_path)
    win = MainWindow(
        worker=worker,
        shortcut_manager=GlobalShortcutManager(backend=_FakeHotkeyBackend()),
        config_file=cfg_path,
        install_native_filter=False,
    )
    win.move(-3000, -3000)
    win.show()
    _pump(qapp, 0.1)

    states = [
        # 1. Idle
        AppState(execution_status=ExecutionStatus.IDLE, current_operation="Idle"),
        # 2. Single MCQ running
        AppState(
            browser_state=ConnectionState.CONNECTED,
            page_type=PageType.MCQ_PRACTICE,
            logged_in=True,
            solver_mode=SolverMode.SINGLE,
            mcq_mode=McqMode.SINGLE,
            execution_status=ExecutionStatus.ANALYZING,
            current_operation="Analyzing MCQ",
        ),
        # 3. Auto MCQ running
        AppState(
            browser_state=ConnectionState.CONNECTED,
            page_type=PageType.MCQ_PRACTICE,
            logged_in=True,
            solver_mode=SolverMode.AUTOPILOT,
            mcq_mode=McqMode.AUTO,
            auto_mcq_running=True,
            execution_status=ExecutionStatus.ANALYZING_NEXT,
            current_operation="Analyzing MCQ #2",
        ),
        # 4. Coding solver running
        AppState(
            browser_state=ConnectionState.CONNECTED,
            page_type=PageType.CODING_PRACTICE,
            logged_in=True,
            solver_mode=SolverMode.SINGLE,
            execution_status=ExecutionStatus.ANALYZING,
            current_operation="Analyzing CODING",
            active_url="https://learning.ccbp.in/question/66bfdee7-4585-45a9-abc6-75d304ccefd6-very-long-slug",
        ),
        # 5. Stop Auto MCQ
        AppState(
            browser_state=ConnectionState.CONNECTED,
            page_type=PageType.MCQ_PRACTICE,
            logged_in=True,
            mcq_mode=McqMode.AUTO,
            execution_status=ExecutionStatus.STOPPED,
            current_operation="Stopped",
            last_stop_reason="Auto MCQ stopped by user.",
        ),
        # 6. Stop All
        AppState(
            browser_state=ConnectionState.CONNECTED,
            page_type=PageType.CODING_PRACTICE,
            logged_in=True,
            execution_status=ExecutionStatus.STOPPED,
            current_operation="Emergency Stopped",
            last_stop_reason="Stop All button clicked",
        ),
        # 7. Error
        AppState(
            browser_state=ConnectionState.CONNECTED,
            page_type=PageType.MCQ_PRACTICE,
            logged_in=True,
            execution_status=ExecutionStatus.ERROR,
            current_operation="Error",
            last_error_reason="RuntimeError: dictionary changed size during iteration while inspecting DOM",
        ),
        # 8. Completed
        AppState(
            browser_state=ConnectionState.CONNECTED,
            page_type=PageType.PRACTICE_COMPLETED,
            logged_in=True,
            execution_status=ExecutionStatus.COMPLETED,
            current_operation="Completed",
            solved_count=5,
            mcq_solved_count=5,
        ),
    ]

    for size in ((1120, 740), (940, 620)):
        win.resize(*size)
        for st in states:
            win._dashboard.apply_state(st)
            _pump(qapp, 0.03)
            _assert_dashboard_clean(win)

    win.close()
    assert not worker.isRunning()


def test_repeated_stop_all_preserves_geometry_and_clickability(qapp, tmp_path):
    cfg_path = tmp_path / "cfg.json"
    worker = BotWorkerThread(poll_interval_s=0.01, use_mock_browser=True, config_file=cfg_path)
    win = MainWindow(
        worker=worker,
        shortcut_manager=GlobalShortcutManager(backend=_FakeHotkeyBackend()),
        config_file=cfg_path,
        install_native_filter=False,
    )
    win.move(-3000, -3000)
    win.show()
    _pump(qapp, 0.1)

    initial_right_size = win._dashboard._right_card.size()
    for _ in range(3):
        win._dashboard._btn_stop_all.click()
        _pump(qapp, 0.1)
        _assert_dashboard_clean(win)
        assert win._dashboard._btn_launch_browser.isEnabled()
        assert win._dashboard._btn_stop_all.isEnabled()
        assert win._dashboard._btn_solve_coding.isEnabled()
        assert win._dashboard._btn_typing_mode.isEnabled()

    assert abs(win._dashboard._right_card.width() - initial_right_size.width()) <= 4
    win.close()
    assert not worker.isRunning()
