"""Tests for portal login detection, submit verification, transition guards, error feedback, and exec removal."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pytest

from smartsolver.browser.mcq_dom import (
    compute_question_fingerprint,
    verify_submission_accepted,
    wait_and_click_submit,
    wait_for_next_question,
)
from smartsolver.browser.portal import inspect_portal_status
from smartsolver.shortcuts import GlobalShortcutManager
from smartsolver.state import AppState, CommandType, ConnectionState, ExecutionStatus
from smartsolver.ui.main_window import MainWindow
from smartsolver.worker import BotWorkerThread


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class _FakeHotkeyBackend:
    def register(self, hotkey_id: int, combo: str) -> tuple[bool, str]:
        return True, ""

    def unregister(self, hotkey_id: int) -> None:
        return None


class _PortalTab:
    def __init__(
        self,
        url: str,
        identity: str = "",
        auth_info: dict | None = None,
        page_type_str: str = "PORTAL_DASHBOARD",
    ) -> None:
        self.url = url
        self._identity = identity
        self._auth_info = auth_info or {}
        self._page_type_str = page_type_str

    def evaluate(self, script: str, arg=None):
        if "visibilityState" in script:
            return True
        if "ProfileContainer" in script and "pipeMatch" in script:
            return self._identity
        if "hasLoginInput" in script and "hasMcqOptions" in script:
            return self._auth_info
        if "isExplicitMcqHeader" in script and "hasWritableEditor" in script:
            return self._page_type_str
        return None


class _PortalContext:
    def __init__(self, tab: _PortalTab) -> None:
        self.pages = [tab]


def test_portal_auth_detection_distinguishes_disconnected_login_authenticated_practice_and_completed():
    dis = inspect_portal_status(None)
    assert dis.connected is False
    assert dis.logged_in is False
    assert dis.portal_state == "DISCONNECTED"

    login_tab = _PortalTab(
        url="https://accounts.ccbp.in/login?mode=otp",
        identity="",
        auth_info={"hasLoginInput": True, "loginText": True, "isAccountsHost": True},
        page_type_str="LOGIN",
    )
    login_status = inspect_portal_status(_PortalContext(login_tab))
    assert login_status.connected is True
    assert login_status.logged_in is False
    assert login_status.portal_state == "LOGIN_PAGE"

    auth_tab = _PortalTab(
        url="https://learning.ccbp.in/",
        identity="Rhishikesh | ID: N26MH01A033",
        auth_info={"hasProfile": True},
        page_type_str="PORTAL_DASHBOARD",
    )
    auth_status = inspect_portal_status(_PortalContext(auth_tab))
    assert auth_status.connected is True
    assert auth_status.logged_in is True
    assert auth_status.portal_state == "AUTHENTICATED"
    assert auth_status.portal_identity == "Rhishikesh | ID: N26MH01A033"

    practice_tab = _PortalTab(
        url="https://learning.ccbp.in/question/123",
        identity="Rhishikesh | ID: N26MH01A033",
        auth_info={"hasProfile": True, "hasPracticeAction": True, "hasPortalControls": True},
        page_type_str="MCQ_PRACTICE",
    )
    practice_status = inspect_portal_status(_PortalContext(practice_tab))
    assert practice_status.logged_in is True
    assert practice_status.portal_state == "PRACTICE_ACTIVE"

    done_tab = _PortalTab(
        url="https://learning.ccbp.in/question/123",
        identity="Rhishikesh | ID: N26MH01A033",
        auth_info={"hasProfile": True, "hasCompletion": True},
        page_type_str="PRACTICE_COMPLETED",
    )
    done_status = inspect_portal_status(_PortalContext(done_tab))
    assert done_status.logged_in is True
    assert done_status.portal_state == "PRACTICE_COMPLETED"


class _ControlStateTab:
    """Simulates disabled/delayed submit, submission verification, and post-submit Next transition."""

    def __init__(self, states: list[dict], click_result: str | None = "submit answer") -> None:
        self._states = list(states)
        self._idx = 0
        self._click_result = click_result
        self.clicked_actions: list[str] = []
        self.completed = False
        self.current_data = {
            "questionText": "Question 1 / 2: What is 2+2?",
            "codeText": "",
            "options": [
                {"id": 0, "text": "4", "rawText": "4"},
                {"id": 1, "text": "5", "rawText": "5"},
            ],
            "blanks": [],
        }

    def bring_to_front(self) -> None:
        return None

    def evaluate(self, script: str, arg=None):
        if "completionPhrases" in script:
            return self.completed
        if "submitPresent" in script and "hasNext" in script:
            st = self._states[min(self._idx, len(self._states) - 1)]
            if self._idx < len(self._states) - 1:
                self._idx += 1
            return st
        if "excludedWords" in script and arg in ("submit", "next"):
            self.clicked_actions.append(arg)
            if arg == "next":
                self.current_data = {
                    "questionText": "Question 2 / 2: What is 3+3?",
                    "codeText": "",
                    "options": [
                        {"id": 0, "text": "6", "rawText": "6"},
                        {"id": 1, "text": "7", "rawText": "7"},
                    ],
                    "blanks": [],
                }
                self._states = [{"supported": True, "submitPresent": True, "submitEnabled": True, "submitLabel": "submit", "hasNext": False, "nextLabel": ""}]
                self._idx = 0
                return "next"
            return self._click_result
        if "data-bot-opt-id" in script and "questionTextWithBlanks" in script:
            return self.current_data
        return None


def test_disabled_submit_button_reports_clear_reason():
    tab = _ControlStateTab(
        states=[
            {"supported": True, "submitPresent": True, "submitEnabled": False, "submitLabel": "submit", "hasNext": False, "nextLabel": ""},
        ]
    )
    clicked, reason = wait_and_click_submit(tab, timeout_s=0.15, poll_s=0.03)
    assert clicked is None
    assert "disabled" in reason.lower()
    assert tab.clicked_actions == []


def test_delayed_submit_button_renders_and_clicks():
    tab = _ControlStateTab(
        states=[
            {"supported": True, "submitPresent": False, "submitEnabled": False, "submitLabel": "", "hasNext": False, "nextLabel": ""},
            {"supported": True, "submitPresent": True, "submitEnabled": False, "submitLabel": "submit answer", "hasNext": False, "nextLabel": ""},
            {"supported": True, "submitPresent": True, "submitEnabled": True, "submitLabel": "submit answer", "hasNext": False, "nextLabel": ""},
        ],
        click_result="submit answer",
    )
    clicked, reason = wait_and_click_submit(tab, timeout_s=0.5, poll_s=0.02)
    assert clicked == "submit answer"
    assert reason == ""
    assert tab.clicked_actions == ["submit"]


def test_submission_verification_rejects_unaccepted_submit():
    tab = _ControlStateTab(
        states=[
            {"supported": True, "submitPresent": True, "submitEnabled": True, "submitLabel": "submit", "hasNext": False, "nextLabel": ""},
        ]
    )
    fp = compute_question_fingerprint(tab.current_data)
    accepted, msg = verify_submission_accepted(tab, previous_fingerprint=fp, timeout_s=0.15, poll_s=0.03)
    assert accepted is False
    assert "did not confirm" in msg.lower()


def test_post_submit_feedback_banner_does_not_trigger_false_transition():
    q1 = {
        "questionText": "Question 1 / 2: What is 2+2?",
        "codeText": "",
        "options": [
            {"id": 0, "text": "4", "rawText": "4"},
            {"id": 1, "text": "5", "rawText": "5"},
        ],
        "blanks": [],
    }
    fp1 = compute_question_fingerprint(q1)
    q1_feedback = {
        "questionText": "Question 1 / 2: What is 2+2? Correct! Explanation: 2+2=4 Next Question",
        "codeText": "",
        "options": q1["options"],
        "blanks": [],
    }
    # Even when feedback/explanation text alters raw fingerprint, wait_for_next_question must NOT treat Q1 as Q2
    assert compute_question_fingerprint(q1_feedback) != fp1

    tab = _ControlStateTab(
        states=[
            {"supported": True, "submitPresent": False, "submitEnabled": False, "submitLabel": "", "hasNext": True, "nextLabel": "next"},
        ]
    )
    tab.current_data = q1_feedback
    status, next_data = wait_for_next_question(
        tab,
        previous_fingerprint=fp1,
        timeout_s=1.0,
        poll_s=0.03,
        previous_data=q1,
    )
    assert status == "next_loaded"
    assert "next" in tab.clicked_actions
    assert next_data is not None
    assert "3+3" in next_data["questionText"]


def test_unsafe_exec_removed_and_full_error_displayed(qapp, tmp_path):
    assert not hasattr(CommandType, "TOGGLE_LOCAL_PY_EXEC")
    state = AppState()
    assert not hasattr(state, "local_python_exec_enabled")

    cfg_path = tmp_path / "user_config.json"
    worker = BotWorkerThread(poll_interval_s=0.01, use_mock_browser=True, config_file=cfg_path)
    win = MainWindow(
        worker=worker,
        shortcut_manager=GlobalShortcutManager(backend=_FakeHotkeyBackend()),
        config_file=cfg_path,
        install_native_filter=False,
    )
    assert not hasattr(win._dashboard, "_chk_local_py")
    assert not hasattr(win._dashboard, "toggle_local_py_exec_requested")

    full_err = "RuntimeError: dictionary changed size during iteration"
    err_state = AppState(
        execution_status=ExecutionStatus.ERROR,
        browser_state=ConnectionState.CONNECTED,
        portal_state="PRACTICE_ACTIVE",
        logged_in=True,
        mcq_selection_result="[0] Option A",
        mcq_submission_result="Failed",
        last_selection_result="[0] Option A",
        last_submission_result="Failed",
        last_error_reason=full_err,
        last_testcase_summary=full_err,
    )
    win._dashboard.apply_state(err_state)
    assert win._dashboard._lbl_error_reason.text() == f"Error: {full_err}"
    assert not win._dashboard._lbl_error_reason.isHidden()
    assert "Submit: Failed" in win._dashboard._lbl_selection_result.text()
    assert "Practice Active" in win._dashboard._lbl_browser_state.text()

    win.close()
    assert not worker.isRunning()
