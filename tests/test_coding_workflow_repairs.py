"""Comprehensive Phase 11 regression tests for repaired Coding Automation workflow, Booking Tracker, stale detection, and state machine."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pytest

from smartsolver.ai.gemini import GeminiClient, GeminiConfig
from smartsolver.browser.coding_nav import (
    CodingExecutionState,
    CodingQuestionStateTracker,
    verify_coding_testcases_detailed,
)
from smartsolver.browser.editor_dom import click_run_and_read_testcases
from smartsolver.shortcuts import DEFAULT_SHORTCUTS, GlobalShortcutManager
from smartsolver.solvers.coding import (
    CodingQuestionType,
    detect_coding_question_type,
    extract_protected_default_test,
    preserve_protected_default_test,
    solve_coding_question,
)
from smartsolver.state import CommandType, ExecutionStatus
from smartsolver.ui.main_window import MainWindow
from smartsolver.worker import BotWorkerThread


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _pump_until(app: QApplication, predicate, timeout_s: float = 6.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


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


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


BOOKING_STARTER_CODE = """class Booking:
    def __init__(self, total_slots):
        pass

    def book_slot(self, name):
        pass


# Do not edit or delete default_test
def default_test():
    b = Booking(2)
    assert b.book_slot("Alice") == "Booked"
    assert b.book_slot("Bob") == "Booked"
    assert b.book_slot("Charlie") == "Full"
default_test()
"""


class _EndToEndCodingPortalTab:
    """Rich mocked portal supporting Question A (Standard I/O), Question B (Booking Tracker class-based),
    stale indicators, Compiled-Only outputs, back-arrow locator, and fresh section progress."""

    def __init__(self, questions: list[dict], start_view: str = "problem", start_index: int = 0) -> None:
        self.questions = [dict(q) for q in questions]
        self.view = start_view
        self.current_idx = start_index
        self.url = self._make_url()
        self.editor_codes = [q.get("starter", "") for q in self.questions]
        self.injected_history: dict[str, list[str]] = {}
        self.run_counts: dict[str, int] = {}
        self.submit_counts: dict[str, int] = {}
        self.opened_ids: list[str] = []
        self.back_clicks: int = 0
        self._tagged_back = False
        self._tagged_submit = False
        self._running_polls_left = 0
        self._run_executed_for_current = False

    def _make_url(self) -> str:
        if self.view == "list":
            return "https://learning.ccbp.in/course/python-oop-section"
        return self.questions[self.current_idx]["url"]

    def bring_to_front(self) -> None:
        return None

    def goto(self, url: str, wait_until: str = "domcontentloaded") -> None:
        self.url = url

    def screenshot(self, type: str = "jpeg", quality: int = 60) -> bytes:
        return b"JPEG"

    def locator(self, selector: str):
        tab = self

        class _Loc:
            def __init__(self, sel: str) -> None:
                self._sel = sel
                self.first = self

            def count(self) -> int:
                if self._sel == '[data-bot-coding-back="1"]' and tab._tagged_back:
                    return 1
                if self._sel == '[data-bot-coding-submit="1"]' and tab._tagged_submit:
                    return 1
                return 0

            def scroll_into_view_if_needed(self, timeout: int = 1000) -> None:
                return None

            def click(self, timeout: int = 1800) -> None:
                if self._sel == '[data-bot-coding-back="1"]':
                    tab.back_clicks += 1
                    tab.view = "list"
                    tab.url = tab._make_url()
                elif self._sel == '[data-bot-coding-submit="1"]':
                    q = tab.questions[tab.current_idx]
                    tab.submit_counts[q["id"]] = tab.submit_counts.get(q["id"], 0) + 1
                    q["status"] = "Solved"

        return _Loc(selector)

    def evaluate(self, script: str, arg=None):
        q = self.questions[self.current_idx]
        if "visibilityState" in script:
            return True
        if "idMatch" in script or "pipeMatch" in script:
            return "Student | ID: N26MH01A033"
        if "hasLoginInput" in script and "hasMcqOptions" in script:
            return {
                "hasLoginInput": False,
                "hasProfile": True,
                "hasPracticeAction": self.view == "problem",
                "hasPortalControls": self.view == "problem",
                "isDashboard": self.view == "list",
            }
        if "isExplicitMcqHeader" in script:
            return "CODING_PRACTICE" if self.view == "problem" else "PORTAL_DASHBOARD"
        if "hasCodingHeading" in script:
            return {
                "title": q["title"],
                "url": q["url"],
                "rawId": q["id"],
                "status": q["status"],
                "hasStatusBadge": True,
                "hasCodingHeading": True,
            }
        if "scrollTop = d.scrollHeight" in script and "editorTabs" in script:
            return {"description": q["description"], "images": [], "editorTabs": []}
        if "ace.edit" in script and "getValue" in script and "setValue" not in script:
            return self.editor_codes[self.current_idx]
        if "updatedEditor" in script:
            code = str(arg or "")
            self.editor_codes[self.current_idx] = code
            self.injected_history.setdefault(q["id"], []).append(code)
            return {"updatedEditor": True, "calledOnChange": True}
        if "Write some code before running" in script:
            return False
        if "isRunning" in script and "sig" in script:
            # _SNAPSHOT_EXECUTION_PANEL_JS
            if not self._run_executed_for_current:
                return {"sig": q.get("stale_sig", ""), "isRunning": False}
            if self._running_polls_left > 0:
                return {"sig": "Running...", "isRunning": True}
            return {"sig": q.get("result_sig", f"result:{q['id']}:{self.run_counts.get(q['id'], 0)}"), "isRunning": False}
        if "run code" in script and "run tests" in script:
            self.run_counts[q["id"]] = self.run_counts.get(q["id"], 0) + 1
            self._run_executed_for_current = True
            self._running_polls_left = 1
            return True
        if "redFailedLines" in script:
            if self._running_polls_left > 0:
                self._running_polls_left -= 1
                return {"done": False, "running": True}
            return dict(q["run_result"])
        if "data-bot-coding-submit" in script:
            self._tagged_submit = True
            return {"found": True, "label": "submit", "cx": 500, "cy": 600}
        if "submitWords" in script and arg == "submit":
            self.submit_counts[q["id"]] = self.submit_counts.get(q["id"], 0) + 1
            q["status"] = "Solved"
            return "submit"
        if "INSPECT_CODING" in script or "submission accepted" in script:
            return {"state": "ACCEPTED", "detail": "submission accepted"}
        if "headingCandidates" in script and "data-bot-coding-back" in script:
            self._tagged_back = True
            return {
                "found": True,
                "tag": "button",
                "role": "button",
                "ariaLabel": "Coding Practice Back",
                "cx": 40,
                "cy": 80,
                "rect": {"x": 24, "y": 64, "width": 32, "height": 32},
            }
        if 'querySelector(\'[data-bot-coding-back="1"]\')' in script:
            self.back_clicks += 1
            self.view = "list"
            self.url = self._make_url()
            return True
        if "questionRow" in script and "items" in script:
            return {
                "sectionTitle": "Python OOP & I/O",
                "sectionUrl": "https://learning.ccbp.in/course/python-oop-section",
                "hasEditor": self.view == "problem",
                "items": [
                    {
                        "rawId": item["id"],
                        "title": item["title"],
                        "url": item["url"],
                        "statusRaw": item["status"],
                        "domIndex": idx,
                    }
                    for idx, item in enumerate(self.questions)
                ],
            }
        if "targetId" in script and "Question item not found" in script:
            tid = str((arg or {}).get("identifier") or "")
            for idx, item in enumerate(self.questions):
                if item["id"] == tid:
                    self.current_idx = idx
                    self.view = "problem"
                    self.url = self._make_url()
                    self._run_executed_for_current = False
                    self.opened_ids.append(item["id"])
                    return {"clicked": True}
            return {"clicked": False, "reason": "Not found"}
        return None


class _FakePlaywrightManager:
    def __init__(self, tab: _EndToEndCodingPortalTab) -> None:
        self.tab = tab
        self.ctx = type(
            "_Ctx",
            (),
            {"pages": [tab], "closed": False, "new_page": lambda _s: tab, "close": lambda _s: setattr(_s, "closed", True)},
        )()
        self.chromium = type("_Chr", (), {"launch_persistent_context": lambda _s, *a, **kw: self.ctx})()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


def _booking_and_standard_questions() -> list[dict]:
    return [
        {
            "id": "io_q1",
            "title": "Elements Sum",
            "url": "https://learning.ccbp.in/coding/elements-sum",
            "status": "Not Attempted",
            "description": "Read N space-separated integers and print their sum. Input: 1 2 3. Output: 6.",
            "starter": "",
            "run_result": {
                "done": True,
                "all_passed": True,
                "passed": 2,
                "failed": 0,
                "total": 2,
                "case1_passed": True,
                "case2_passed": True,
                "summary": "Case 1: Passed\nCase 2: Passed\nTotal: 2 Passed: 2 Failed: 0",
            },
        },
        {
            "id": "booking_q2",
            "title": "Booking Tracker",
            "url": "https://learning.ccbp.in/coding/booking-tracker",
            "status": "Not Attempted",
            "description": (
                "Implement the Booking class with book_slot method.\n"
                "This question is tested internally using `default_test`. Do not edit or delete `default_test`."
            ),
            "starter": BOOKING_STARTER_CODE,
            "run_result": {
                "done": True,
                "all_passed": True,
                "passed": 1,
                "failed": 0,
                "total": 1,
                "internal_test_status": "Passed",
                "summary": "default_test passed: All internal test cases passed.",
            },
        },
    ]


# ---------------------------------------------------------------------------
# Phase 3, 4 & 11 Tests: Question Type, Booking Tracker default_test, Stale Rejection
# ---------------------------------------------------------------------------


def test_booking_tracker_detection_and_protected_default_test_preservation():
    assert (
        detect_coding_question_type(
            "Implement Booking class. Tested internally using default_test. Do not edit or delete default_test.",
            {"MAIN": BOOKING_STARTER_CODE},
        )
        == CodingQuestionType.CLASS_BASED_INTERNAL
    )
    assert (
        detect_coding_question_type("Read N and print sum of elements.", {"MAIN": ""})
        == CodingQuestionType.STANDARD_IO
    )

    protected = extract_protected_default_test(BOOKING_STARTER_CODE)
    assert "def default_test():" in protected
    assert 'assert b.book_slot("Charlie") == "Full"' in protected

    # Even if AI drops or edits default_test, preserve_protected_default_test restores the exact starter block!
    ai_omitted = "class Booking:\n    def __init__(self, total_slots):\n        self.cap = total_slots\n"
    preserved1 = preserve_protected_default_test(ai_omitted, BOOKING_STARTER_CODE)
    assert protected in preserved1

    ai_modified = (
        "class Booking:\n    pass\n\ndef default_test():\n    print('hacked')\n"
    )
    preserved2 = preserve_protected_default_test(ai_modified, BOOKING_STARTER_CODE)
    assert protected in preserved2
    assert "hacked" not in preserved2


def test_stale_green_indicator_and_compiled_only_rejected():
    # Case A: Compiled Successfully alone MUST NOT count as all tests passed
    ok_comp, _, _, err_comp = verify_coding_testcases_detailed(
        {"done": True, "all_passed": False, "compiled_only": True, "passed": 0, "failed": 0, "total": 0},
        question_type=CodingQuestionType.CLASS_BASED_INTERNAL.value,
    )
    assert ok_comp is False
    assert "compiled successfully" in err_comp.lower()

    # Case B: AssertionError in Booking Tracker default_test output MUST fail even if partial count is positive
    ok_assert, c1, _, err_assert = verify_coding_testcases_detailed(
        {
            "done": True,
            "all_passed": True,
            "passed": 1,
            "failed": 0,
            "total": 1,
            "summary": "Traceback: AssertionError: expected Full got Booked",
        },
        question_type=CodingQuestionType.CLASS_BASED_INTERNAL.value,
    )
    assert ok_assert is False and c1 == "Failed" and "AssertionError" in err_assert

    # Case C: Stale pre-run signature that never updates after clicking Run -> stale_result=True rejected
    class _StaleTab:
        def evaluate(self, script, arg=None):
            if "isRunning" in script and "sig" in script:
                return {"sig": "stale_green_from_previous_run", "isRunning": False}
            if "run code" in script:
                return True
            if "Write some code before running" in script:
                return False
            if "redFailedLines" in script:
                return {"done": True, "all_passed": True, "passed": 2, "failed": 0, "total": 2, "summary": "Case 1: Passed\nCase 2: Passed"}
            return None

    tc = click_run_and_read_testcases(_StaleTab(), max_polls=6, poll_sleep_s=0.01)
    assert tc.get("stale_result") is True
    assert tc.get("all_passed") is False


def test_authoritative_18_state_machine_enforces_rules_5_to_10():
    tracker = CodingQuestionStateTracker()
    keys = ["q1", "https://learning.ccbp.in/coding/q1"]

    assert tracker.transition_exec(keys, CodingExecutionState.ANALYSING)[0] is True
    assert tracker.transition_exec(keys, CodingExecutionState.GENERATING_CODE)[0] is True
    assert tracker.transition_exec(keys, CodingExecutionState.INSERTING_CODE)[0] is True
    assert tracker.transition_exec(keys, CodingExecutionState.READY_TO_RUN)[0] is True
    assert tracker.transition_exec(keys, CodingExecutionState.RUNNING)[0] is True
    assert tracker.transition_exec(keys, CodingExecutionState.VERIFYING_TESTS)[0] is True
    assert tracker.transition_exec(keys, CodingExecutionState.TESTS_PASSED)[0] is True

    # Rule 5: After TESTS_PASSED, cannot regress to GENERATING_CODE or RUNNING!
    assert tracker.transition_exec(keys, CodingExecutionState.GENERATING_CODE)[0] is False
    assert tracker.transition_exec(keys, CodingExecutionState.RUNNING)[0] is False
    # Rule 7: Submit allowed ONLY after READY_TO_SUBMIT (from TESTS_PASSED)
    assert tracker.transition_exec(keys, CodingExecutionState.SUBMITTING)[0] is False
    assert tracker.transition_exec(keys, CodingExecutionState.READY_TO_SUBMIT)[0] is True
    assert tracker.transition_exec(keys, CodingExecutionState.SUBMITTING)[0] is True
    assert tracker.transition_exec(keys, CodingExecutionState.SUBMISSION_CONFIRMED)[0] is True

    # Rule 9: After SUBMISSION_CONFIRMED, cannot generate, run, or submit again!
    assert tracker.transition_exec(keys, CodingExecutionState.GENERATING_CODE)[0] is False
    assert tracker.transition_exec(keys, CodingExecutionState.SUBMITTING)[0] is False
    tracker.mark_failed(keys)  # Failure after submission must NOT clear SUBMISSION_CONFIRMED!
    assert tracker.is_submitted_or_completed(keys) is True
    assert tracker.transition_exec(keys, CodingExecutionState.COMPLETED)[0] is True


# ---------------------------------------------------------------------------
# Phase 11 End-to-End Test:
# Standard Question A -> Solve -> Submit -> Back -> Skip A -> Booking Tracker B (default_test) -> Complete!
# ---------------------------------------------------------------------------


def test_complete_mocked_e2e_workflow_standard_io_then_booking_tracker(qapp, tmp_path: Path):
    cfg_file = tmp_path / "cfg.json"
    questions = _booking_and_standard_questions()
    tab = _EndToEndCodingPortalTab(questions, start_view="problem", start_index=0)
    pm = _FakePlaywrightManager(tab)

    gemini_requests: list[str] = []

    def transport(req, timeout=0):
        body = json.loads(req.data.decode("utf-8"))
        prompt_text = body["contents"][0]["parts"][0]["text"]
        gemini_requests.append(prompt_text)
        if "Booking Tracker" in prompt_text or "BOOKING" in prompt_text.upper() or "book_slot" in prompt_text:
            # Deliberately omit def default_test in AI response to verify automatic protection restores it!
            code = "class Booking:\n    def __init__(self, cap):\n        self.cap = cap\n        self.items = []\n    def book_slot(self, name):\n        if len(self.items) < self.cap:\n            self.items.append(name)\n            return 'Booked'\n        return 'Full'\n"
        else:
            code = "nums = list(map(int, input().split()))\nprint(sum(nums))\n"
        return _FakeResponse({"candidates": [{"content": {"parts": [{"text": f"<SINGLE_CODE>\n{code}\n</SINGLE_CODE>"}]}}]})

    gemini = GeminiClient(GeminiConfig(api_key="MOCK", retry_sleep_s=0.0), transport=transport)
    gemini.best_working_models = ["gemini-2.5-flash"]

    states_seen: list[str] = []
    worker = BotWorkerThread(
        poll_interval_s=0.01,
        use_mock_browser=False,
        gemini_client=gemini,
        playwright_factory=lambda: pm,
        config_file=cfg_file,
        transition_timeout_s=4.0,
        transition_poll_s=0.02,
    )
    worker.state_changed.connect(lambda s: states_seen.append(s.coding_execution_state))
    mgr = GlobalShortcutManager(backend=_FakeHotkeyBackend())
    win = MainWindow(worker=worker, shortcut_manager=mgr, config_file=cfg_file, install_native_filter=False)

    try:
        worker.enqueue(CommandType.LAUNCH_BROWSER)
        assert _pump_until(qapp, lambda: worker.current_state.logged_in is True)

        # Removed Ctrl+Shift+D; preserved Ctrl+Shift+G and Ctrl+Shift+X
        assert "switch_coding_mode" not in DEFAULT_SHORTCUTS
        assert DEFAULT_SHORTCUTS["toggle_coding_automation"] == "Ctrl+Shift+G"
        assert DEFAULT_SHORTCUTS["stop_all_automation"] == "Ctrl+Shift+X"

        # 1. Run Single Coding Practice on Standard I/O question (Elements Sum)
        mgr.dispatch_hotkey_id(mgr._registered_ids["toggle_coding_automation"])
        assert _pump_until(
            qapp,
            lambda: (
                not worker.current_state.coding_automation_running
                and worker.current_state.coding_status_label == "Completed"
            ),
            timeout_s=10.0,
        )

        # Solved ONLY current question; stopped immediately with NO automatic navigation
        assert len(gemini_requests) == 1
        assert tab.run_counts == {"io_q1": 1}
        assert tab.submit_counts == {"io_q1": 1}
        assert tab.back_clicks == 0
        assert tab.opened_ids == []

        # 2. User manually navigates to Booking Tracker (class-based default_test problem) and triggers Single Coding Practice
        tab.current_idx = 1
        tab.url = tab._make_url()
        tab._run_executed_for_current = False
        states_seen.clear()

        mgr.dispatch_hotkey_id(mgr._registered_ids["toggle_coding_automation"])
        assert _pump_until(
            qapp,
            lambda: (
                not worker.current_state.coding_automation_running
                and worker.current_state.coding_status_label == "Completed"
                and worker.current_state.current_coding_question_title == "Booking Tracker"
            ),
            timeout_s=10.0,
        )

        assert len(gemini_requests) == 2
        assert tab.run_counts == {"io_q1": 1, "booking_q2": 1}
        assert tab.submit_counts == {"io_q1": 1, "booking_q2": 1}
        assert tab.back_clicks == 0
        assert tab.opened_ids == []

        # Protected default_test on Booking Tracker was preserved verbatim before insertion!
        injected_booking = tab.injected_history["booking_q2"][0]
        assert "def default_test():" in injected_booking
        assert 'assert b.book_slot("Charlie") == "Full"' in injected_booking
        assert worker.current_state.coding_internal_test_status == "Passed"

        for expected_st in (
            CodingExecutionState.TESTS_PASSED.value,
            CodingExecutionState.READY_TO_SUBMIT.value,
            CodingExecutionState.SUBMITTING.value,
            CodingExecutionState.SUBMISSION_CONFIRMED.value,
            CodingExecutionState.COMPLETED.value,
        ):
            assert expected_st in states_seen
    finally:
        win.close()
        _pump(qapp, 0.08)
