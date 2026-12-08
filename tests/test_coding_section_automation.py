"""Tests for Single Coding Practice automation, simplified Dashboard, shortcuts, and config migration."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pytest

from smartsolver.ai.gemini import GeminiClient, GeminiConfig
from smartsolver.app import build_main_window
from smartsolver.browser.coding_nav import (
    CodingQuestionStateTracker,
    CodingSubmissionState,
    normalize_portal_status,
    verify_coding_testcases_detailed,
)
from smartsolver.config import SecretProtector, load_local_config, save_local_config
from smartsolver.shortcuts import DEFAULT_SHORTCUTS, GlobalShortcutManager
from smartsolver.state import CommandType, ExecutionStatus, McqMode, SolverMode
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


def _pump_until(app: QApplication, predicate, timeout_s: float = 6.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class _FakeHotkeyBackend:
    def __init__(self, fail_combos: set[str] | None = None) -> None:
        self.registered: dict[int, str] = {}
        self.fail_combos: set[str] = fail_combos or set()

    def register(self, hotkey_id: int, combo: str) -> tuple[bool, str]:
        if combo in self.fail_combos:
            return (
                False,
                f"Windows rejected shortcut '{combo}' (error 1409: already registered by another app).",
            )
        self.registered[hotkey_id] = combo
        return True, ""

    def unregister(self, hotkey_id: int) -> None:
        self.registered.pop(hotkey_id, None)


class _FakeProtector:
    def encrypt(self, plaintext: str) -> str:
        return f"ENC::{plaintext}"

    def decrypt(self, token: str) -> str:
        assert token.startswith("ENC::")
        return token[len("ENC::") :]


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


def _mock_coding_gemini(code_map: dict[str, str] | None = None, delay_s: float = 0.0) -> GeminiClient:
    default_code = "n = int(input())\nprint(n * n)\n"
    code_map = code_map or {}

    def transport(req, timeout=0):
        if delay_s > 0:
            time.sleep(delay_s)
        body = json.loads(req.data.decode("utf-8"))
        prompt_text = body["contents"][0]["parts"][0]["text"]
        chosen = default_code
        for key, code in code_map.items():
            if key in prompt_text:
                chosen = code
                break
        xml = f"<SINGLE_CODE>\n{chosen}\n</SINGLE_CODE>"
        return _FakeResponse({"candidates": [{"content": {"parts": [{"text": xml}]}}]})

    c = GeminiClient(GeminiConfig(api_key="MOCK", retry_sleep_s=0.0), transport=transport)
    c.best_working_models = ["gemini-2.5-flash"]
    return c


class _FakeKeyboard:
    def press(self, key: str) -> None:
        return None

    def insert_text(self, text: str) -> None:
        return None


class _FakeMouse:
    def click(self, x: float, y: float) -> None:
        return None


class _CodingPortalTab:
    """Simulates a CCBP Coding Practice question page without section navigation."""

    def __init__(
        self,
        questions: list[dict],
        start_view: str = "problem",
        start_index: int = 0,
        fail_case2_ids: set[str] | None = None,
        reject_submit_ids: set[str] | None = None,
        run_delay_polls: int = 0,
    ) -> None:
        self.questions = [dict(q) for q in questions]
        self.view = start_view
        self.current_idx = start_index
        self.url = self._make_url()
        self.editor_code = ""
        self.injected_codes: list[str] = []
        self.run_calls: list[str] = []
        self.submitted_ids: list[str] = []
        self.back_arrow_clicks = 0
        self.opened_history: list[str] = []
        self.closed = False
        self.fail_case2_ids = fail_case2_ids or set()
        self.reject_submit_ids = reject_submit_ids or set()
        self.run_delay_polls = run_delay_polls
        self._poll_counter = 0
        self.mouse = _FakeMouse()
        self.keyboard = _FakeKeyboard()

    def _make_url(self) -> str:
        if self.view == "list":
            return "https://learning.ccbp.in/course/coding-section-1"
        if self.view == "login":
            return "https://accounts.ccbp.in/login"
        if self.view == "problem" and 0 <= self.current_idx < len(self.questions):
            return self.questions[self.current_idx]["url"]
        return "https://learning.ccbp.in/unknown"

    def bring_to_front(self) -> None:
        return None

    def goto(self, url: str, wait_until: str = "domcontentloaded") -> None:
        self.url = url

    def screenshot(self, type: str = "jpeg", quality: int = 60) -> bytes:
        return b"JPEG"

    def evaluate(self, script: str, arg=None):
        if "visibilityState" in script:
            return True
        if "idMatch" in script or "pipeMatch" in script:
            return "" if self.view == "login" else "Rhishikesh | ID: N26MH01A033"
        if "hasLoginInput" in script and "hasMcqOptions" in script:
            if self.view == "login":
                return {"hasLoginInput": True, "hasProfile": False, "isAccountsHost": True}
            return {
                "hasLoginInput": False,
                "hasProfile": True,
                "hasPracticeAction": self.view == "problem",
                "hasPortalControls": self.view == "problem",
                "isDashboard": self.view == "list",
            }
        if "isExplicitMcqHeader" in script:
            if self.view == "login":
                return "LOGIN"
            if self.view == "problem":
                return "CODING_PRACTICE"
            if self.view == "list":
                return "PORTAL_DASHBOARD"
            return "UNKNOWN"
        if "hasCodingHeading" in script:
            q = self.questions[self.current_idx]
            return {
                "title": q["title"],
                "url": q["url"],
                "rawId": q["id"],
                "status": q["status"],
                "hasCodingHeading": True,
            }
        if "Write some code before running" in script:
            return False
        if "scrollTop = d.scrollHeight" in script and "editorTabs" in script:
            q = self.questions[self.current_idx]
            return {
                "description": f"Problem: {q['title']}\nPrint expected output for {q['id']}.",
                "images": [],
                "editorTabs": [],
            }
        if "ace.edit" in script and "getValue" in script and "setValue" not in script:
            return self.editor_code
        if "updatedEditor" in script:
            code = str(arg or "")
            self.editor_code = code
            self.injected_codes.append(code)
            return {"updatedEditor": True, "calledOnChange": True}
        if "run code" in script:
            q = self.questions[self.current_idx]
            self.run_calls.append(q["id"])
            self._poll_counter = 0
            return True
        if "redFailedLines" in script:
            if self._poll_counter < self.run_delay_polls:
                self._poll_counter += 1
                return {"done": False}
            q = self.questions[self.current_idx]
            if q["id"] in self.fail_case2_ids:
                return {
                    "done": True,
                    "all_passed": False,
                    "passed": 1,
                    "failed": 1,
                    "total": 2,
                    "summary": "Case 1: Passed\nCase 2: Failed (Output Mismatch)",
                }
            return {
                "done": True,
                "all_passed": True,
                "passed": 2,
                "failed": 0,
                "total": 2,
                "summary": "Case 1: Passed\nCase 2: Passed\nPassed 2 / 2",
            }
        if "submitWords" in script and arg == "submit":
            q = self.questions[self.current_idx]
            self.submitted_ids.append(q["id"])
            if q["id"] not in self.reject_submit_ids:
                q["status"] = "Solved"
            return "submit"
        if "INSPECT_CODING" in script or "submission accepted" in script:
            q = self.questions[self.current_idx]
            if q["id"] in self.reject_submit_ids:
                return {"state": "REJECTED", "detail": "submission rejected"}
            return {"state": "ACCEPTED", "detail": "submission accepted"}
        return None


class _FakeContext:
    def __init__(self, tab: _CodingPortalTab) -> None:
        self.pages = [tab]
        self.closed = False

    def new_page(self):
        return self.pages[0]

    def close(self) -> None:
        self.closed = True


class _FakePlaywrightManager:
    def __init__(self, tab: _CodingPortalTab) -> None:
        self.ctx = _FakeContext(tab)
        self.chromium = type(
            "_C",
            (),
            {"launch_persistent_context": lambda _self, *a, **kw: self.ctx},
        )()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


def _sample_questions() -> list[dict]:
    return [
        {"id": "q1", "title": "Hello Loops", "url": "https://learning.ccbp.in/coding/q1", "status": "Solved"},
        {"id": "q2", "title": "Square Numbers", "url": "https://learning.ccbp.in/coding/q2", "status": "Not Attempted"},
        {"id": "q3", "title": "Prime Check", "url": "https://learning.ccbp.in/coding/q3", "status": "Not Attempted"},
    ]


# ---------------------------------------------------------------------------
# 1-10. Core Single Coding Practice Flow & No Automatic Navigation
# ---------------------------------------------------------------------------


def test_single_coding_practice_solves_verifies_submits_once_and_stops(qapp, tmp_path: Path):
    cfg_file = tmp_path / "cfg.json"
    questions = _sample_questions()
    tab = _CodingPortalTab(questions, start_view="problem", start_index=1)  # Square Numbers (q2)
    pm = _FakePlaywrightManager(tab)
    worker = BotWorkerThread(
        poll_interval_s=0.01,
        use_mock_browser=False,
        gemini_client=_mock_coding_gemini(),
        playwright_factory=lambda: pm,
        config_file=cfg_file,
        transition_timeout_s=3.0,
        transition_poll_s=0.02,
    )
    mgr = GlobalShortcutManager(backend=_FakeHotkeyBackend())
    win = MainWindow(worker=worker, shortcut_manager=mgr, config_file=cfg_file, install_native_filter=False)
    try:
        # Simplified Single Coding Practice UI has no whole-section controls or progress indicators
        dash = win._dashboard
        assert dash._coding_card.title_label_text if hasattr(dash._coding_card, "title_label_text") else True
        assert not hasattr(dash, "_btn_coding_mode_section")
        assert not hasattr(dash, "_btn_coding_mode_single")
        assert not hasattr(dash, "_btn_switch_coding_mode")
        assert not hasattr(dash, "_coding_progress_bar")
        assert not hasattr(dash, "_lbl_coding_progress")
        assert not hasattr(dash, "_btn_view_section_progress")
        assert "Single Coding Practice" in dash._lbl_coding_mode_status.text()

        worker.enqueue(CommandType.LAUNCH_BROWSER)
        assert _pump_until(qapp, lambda: worker.current_state.logged_in is True)

        mgr.dispatch_hotkey_id(mgr._registered_ids["toggle_coding_automation"])

        assert _pump_until(
            qapp,
            lambda: (
                not worker.current_state.coding_automation_running
                and worker.current_state.coding_status_label == "Completed"
                and "Case 1: Passed" in dash._lbl_coding_tc_and_sub.text()
            ),
            timeout_s=5.0,
        )
        # Inserted code via editor API, ran once, submitted ONCE, stopped on q2 with ZERO navigation!
        assert len(tab.injected_codes) == 1
        assert "print(n * n)" in tab.editor_code
        assert tab.run_calls == ["q2"]
        assert tab.submitted_ids == ["q2"]
        assert tab.back_arrow_clicks == 0
        assert tab.opened_history == []
        assert worker.current_state.current_coding_question_title == "Square Numbers"
        assert worker.current_state.coding_case1_status == "Passed"
        assert worker.current_state.coding_case2_status == "Passed"
        assert worker.current_state.coding_solved_count == 1
        assert worker.current_state.verified_submissions_count == 1
        assert "Square Numbers" in dash._lbl_coding_question_title.text()
        assert "Case 1: Passed" in dash._lbl_coding_tc_and_sub.text()
        assert "Case 2: Passed" in dash._lbl_coding_tc_and_sub.text()
        assert "Submission:" in dash._lbl_coding_tc_and_sub.text()
    finally:
        win.close()
        _pump(qapp, 0.08)


def test_failed_case2_prevents_submission_and_pauses_with_question_title(qapp, tmp_path: Path):
    cfg_file = tmp_path / "cfg.json"
    questions = [
        {"id": "q2", "title": "Failing Pattern", "url": "https://learning.ccbp.in/coding/q2", "status": "Not Attempted"},
    ]
    tab = _CodingPortalTab(questions, start_view="problem", start_index=0, fail_case2_ids={"q2"})
    pm = _FakePlaywrightManager(tab)
    worker = BotWorkerThread(
        poll_interval_s=0.01,
        use_mock_browser=False,
        gemini_client=_mock_coding_gemini(),
        playwright_factory=lambda: pm,
        config_file=cfg_file,
        transition_timeout_s=3.0,
        transition_poll_s=0.02,
    )
    mgr = GlobalShortcutManager(backend=_FakeHotkeyBackend())
    win = MainWindow(worker=worker, shortcut_manager=mgr, config_file=cfg_file, install_native_filter=False)
    try:
        worker.enqueue(CommandType.LAUNCH_BROWSER)
        assert _pump_until(qapp, lambda: worker.current_state.logged_in is True)

        mgr.dispatch_hotkey_id(mgr._registered_ids["toggle_coding_automation"])
        assert _pump_until(
            qapp,
            lambda: (
                not worker.current_state.coding_automation_running
                and worker.current_state.coding_status_label == "Paused"
            ),
            timeout_s=6.0,
        )

        # Bounded 3 attempts, NEVER submitted, NO navigation
        assert tab.run_calls.count("q2") == 3
        assert tab.submitted_ids == []
        assert tab.back_arrow_clicks == 0
        assert worker.current_state.execution_status == ExecutionStatus.ERROR
        assert "Failing Pattern" in worker.current_state.current_coding_question_title
    finally:
        win.close()
        _pump(qapp, 0.08)


def test_rejected_submission_reports_error_and_does_not_count_solved(qapp, tmp_path: Path):
    cfg_file = tmp_path / "cfg.json"
    questions = [
        {"id": "q2", "title": "Rejected Task", "url": "https://learning.ccbp.in/coding/q2", "status": "Not Attempted"},
    ]
    tab = _CodingPortalTab(questions, start_view="problem", start_index=0, reject_submit_ids={"q2"})
    pm = _FakePlaywrightManager(tab)
    worker = BotWorkerThread(
        poll_interval_s=0.01,
        use_mock_browser=False,
        gemini_client=_mock_coding_gemini(),
        playwright_factory=lambda: pm,
        config_file=cfg_file,
        transition_timeout_s=3.0,
        transition_poll_s=0.02,
    )
    mgr = GlobalShortcutManager(backend=_FakeHotkeyBackend())
    win = MainWindow(worker=worker, shortcut_manager=mgr, config_file=cfg_file, install_native_filter=False)
    try:
        worker.enqueue(CommandType.LAUNCH_BROWSER)
        assert _pump_until(qapp, lambda: worker.current_state.logged_in is True)

        win._dashboard._btn_start_coding_auto.click()
        assert _pump_until(
            qapp,
            lambda: (
                not worker.current_state.coding_automation_running
                and worker.current_state.execution_status == ExecutionStatus.ERROR
            ),
            timeout_s=6.0,
        )
        assert worker.current_state.coding_solved_count == 0
        assert worker.current_state.verified_submissions_count == 0
        assert "Rejected" in worker.current_state.coding_submission_result
    finally:
        win.close()
        _pump(qapp, 0.08)


# ---------------------------------------------------------------------------
# 11-14. Shortcuts, Start/Stop Toggle, Stop All, Conflict Fallback & Migration
# ---------------------------------------------------------------------------


def test_single_coding_shortcuts_start_stop_dedup_and_emergency_stop_all(qapp, tmp_path: Path):
    cfg_file = tmp_path / "cfg.json"
    questions = _sample_questions()
    tab = _CodingPortalTab(questions, start_view="problem", start_index=1, run_delay_polls=8)
    pm = _FakePlaywrightManager(tab)
    worker = BotWorkerThread(
        poll_interval_s=0.01,
        use_mock_browser=False,
        gemini_client=_mock_coding_gemini(delay_s=0.08),
        playwright_factory=lambda: pm,
        config_file=cfg_file,
        transition_timeout_s=4.0,
        transition_poll_s=0.02,
    )
    mgr = GlobalShortcutManager(backend=_FakeHotkeyBackend())
    win = MainWindow(worker=worker, shortcut_manager=mgr, config_file=cfg_file, install_native_filter=False)
    try:
        worker.enqueue(CommandType.LAUNCH_BROWSER)
        assert _pump_until(qapp, lambda: worker.current_state.logged_in is True)

        # Whole-section switch shortcut removed; Start/Stop & Emergency Stop & MCQ preserved
        assert "switch_coding_mode" not in DEFAULT_SHORTCUTS
        assert DEFAULT_SHORTCUTS["toggle_coding_automation"] == "Ctrl+Shift+G"
        assert DEFAULT_SHORTCUTS["stop_all_automation"] == "Ctrl+Shift+X"
        assert DEFAULT_SHORTCUTS["switch_mcq_mode"] == "Ctrl+Shift+M"
        assert DEFAULT_SHORTCUTS["toggle_auto_mcq"] == "Ctrl+Shift+A"

        loop_starts = {"count": 0}
        orig_loop = worker._run_coding_automation_loop

        def _counting_loop():
            loop_starts["count"] += 1
            return orig_loop()

        worker._run_coding_automation_loop = _counting_loop  # type: ignore[method-assign]
        toggle_id = mgr._registered_ids["toggle_coding_automation"]

        # Repeated Ctrl+Shift+G presses while starting only start ONE workflow
        mgr.dispatch_hotkey_id(toggle_id)
        mgr.dispatch_hotkey_id(toggle_id)
        assert _pump_until(
            qapp,
            lambda: worker.current_state.coding_automation_running is True
            and "Stop Coding" in win._dashboard._btn_start_coding_auto.text(),
        )
        assert loop_starts["count"] == 1
        assert win._dashboard._btn_stop_coding_auto.isEnabled() is True

        # Pressing Ctrl+Shift+G again stops immediately, keeps browser open, prevents submission
        _pump(qapp, 0.04)
        mgr.dispatch_hotkey_id(toggle_id)
        assert _pump_until(
            qapp,
            lambda: (
                worker.current_state.coding_automation_running is False
                and worker.current_state.execution_status == ExecutionStatus.STOPPED
            ),
            timeout_s=3.0,
        )
        assert pm.ctx.closed is False
        assert tab.closed is False
        assert len(tab.submitted_ids) == 0

        # Emergency Stop All (Ctrl+Shift+X) cancels coding automation without closing browser
        mgr.dispatch_hotkey_id(toggle_id)
        assert _pump_until(qapp, lambda: worker.current_state.coding_automation_running is True)
        mgr.dispatch_hotkey_id(mgr._registered_ids["stop_all_automation"])
        assert _pump_until(
            qapp,
            lambda: (
                worker.current_state.coding_automation_running is False
                and worker.current_state.execution_status == ExecutionStatus.STOPPED
            ),
            timeout_s=3.0,
        )
        assert pm.ctx.closed is False
    finally:
        win.close()
        _pump(qapp, 0.08)

    # Restart never auto-starts automation
    win2 = build_main_window(live=False, config_file=cfg_file)
    try:
        _pump(qapp, 0.12)
        assert win2._worker.current_state.coding_automation_running is False
        assert win2._worker.current_state.auto_mcq_running is False
    finally:
        win2.close()
        _pump(qapp, 0.08)


def test_config_migration_preserves_encrypted_api_key_and_mcq_preferences(tmp_path: Path):
    cfg_file = tmp_path / "legacy_cfg.json"
    origin_file = tmp_path / ".bot_origin_id"
    protector = _FakeProtector()

    legacy_payload = {
        "user_name": "StudentA",
        "machine_id": "M123",
        "solved_count": 12,
        "api_key_dpapi": protector.encrypt("AIzaSyLEGACY_SECRET_12345"),
        "mcq_mode": McqMode.AUTO.value,
        "coding_mode": "Whole Section Coding Practice",
        "shortcuts": {
            "switch_mcq_mode": "Ctrl+Shift+M",
            "toggle_auto_mcq": "Ctrl+Shift+A",
            "switch_coding_mode": "Ctrl+Shift+D",
            "toggle_coding_automation": "Ctrl+Alt+G",
            "stop_all_automation": "Ctrl+Shift+X",
        },
        "global_shortcuts_enabled": True,
    }
    cfg_file.write_text(json.dumps(legacy_payload, indent=2), encoding="utf-8")

    cfg = load_local_config(
        config_file=cfg_file,
        origin_file=origin_file,
        prefer_env_key=False,
        protector=protector,
    )
    assert cfg.api_key == "AIzaSyLEGACY_SECRET_12345"
    assert cfg.api_key_source == "dpapi"
    assert cfg.mcq_mode == McqMode.AUTO.value
    assert "switch_coding_mode" not in cfg.shortcuts
    assert cfg.shortcuts["toggle_coding_automation"] == "Ctrl+Alt+G"
    assert cfg.shortcuts["switch_mcq_mode"] == "Ctrl+Shift+M"
    assert not hasattr(cfg, "coding_mode")

    raw_after = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert "coding_mode" not in raw_after
    assert "switch_coding_mode" not in raw_after.get("shortcuts", {})
    assert raw_after["api_key_dpapi"] == "ENC::AIzaSyLEGACY_SECRET_12345"
    assert raw_after["mcq_mode"] == McqMode.AUTO.value


def test_testcase_verifier_and_coding_shortcut_conflict_fallback(qapp, tmp_path: Path):
    ok, c1, c2, err = verify_coding_testcases_detailed(
        {"all_passed": False, "passed": 1, "failed": 1, "total": 2, "summary": "Case 1: Passed\nCase 2: Failed"}
    )
    assert ok is False and c1 == "Passed" and c2 == "Failed" and err

    ok3, p1, p2, err3 = verify_coding_testcases_detailed(
        {"all_passed": True, "passed": 2, "failed": 0, "total": 2, "summary": "Case 1: Passed\nCase 2: Passed"}
    )
    assert ok3 is True and p1 == "Passed" and p2 == "Passed" and err3 == ""

    assert normalize_portal_status("Solved") == "Solved"
    assert normalize_portal_status("Not Attempted") == "Not Attempted"
    assert normalize_portal_status("Weird Mystery Tag") == "Unknown"

    backend = _FakeHotkeyBackend(fail_combos={"Ctrl+Shift+G"})
    mgr = GlobalShortcutManager(backend=backend)
    win = MainWindow(shortcut_manager=mgr, config_file=tmp_path / "c.json", install_native_filter=False)
    try:
        _pump(qapp, 0.1)
        assert "toggle_coding_automation" in mgr.conflicts
        assert mgr.is_globally_registered("toggle_coding_automation") is False
        alt_g = mgr.alternatives["toggle_coding_automation"]
        assert alt_g and alt_g != "Ctrl+Shift+G"
        assert win._dashboard._btn_start_coding_auto.isEnabled() is True
    finally:
        win.close()
        _pump(qapp, 0.08)


def test_duplicate_submission_state_machine_enforces_strict_transitions():
    tracker = CodingQuestionStateTracker()
    keys = ["q1", "https://learning.ccbp.in/coding/q1"]

    assert tracker.get_state(keys) == CodingSubmissionState.NOT_STARTED
    ok_sub, err_sub = tracker.begin_submitting(keys)
    assert ok_sub is False and "NOT_STARTED" in err_sub

    assert tracker.begin_solving(keys) == (True, "")
    assert tracker.begin_submitting(keys)[0] is False
    assert tracker.mark_tests_passed(keys) is True
    assert tracker.begin_submitting(keys) == (True, "")

    tracker.mark_submitted(["q1"])
    assert tracker.get_state(["https://learning.ccbp.in/coding/q1"]) == CodingSubmissionState.SUBMITTED
    assert tracker.can_solve(["https://learning.ccbp.in/coding/q1"])[0] is False
    assert tracker.begin_submitting(keys)[0] is False

    tracker.mark_completed(keys)
    assert tracker.get_state(keys) == CodingSubmissionState.COMPLETED
