"""Tests for unified MCQ keyboard shortcuts: Switch MCQ Mode, Toggle Auto MCQ, Safety, and Sync."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pytest

from smartsolver.ai.gemini import GeminiClient, GeminiConfig
from smartsolver.app import build_main_window
from smartsolver.config import LocalConfig, load_local_config, save_local_config
from smartsolver.shortcuts import ACTION_SPECS, DEFAULT_SHORTCUTS, GlobalShortcutManager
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


def _pump_until(app: QApplication, predicate, timeout_s: float = 4.0) -> bool:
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


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


def _mock_gemini(delay_s: float = 0.05) -> GeminiClient:
    def transport(req, timeout=0):
        if delay_s > 0:
            time.sleep(delay_s)
        payload = {
            "selected_option_ids": [0],
            "selected_option_texts": ["Correct"],
            "reasoning_summary": "Option 0 is correct.",
            "confidence": 0.95,
        }
        return _FakeResponse({"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]})

    c = GeminiClient(GeminiConfig(api_key="MOCK", retry_sleep_s=0.0), transport=transport)
    c.best_working_models = ["gemini-2.5-flash"]
    return c


class _SlowMultiQuestionTab:
    """Fake multi-question CCBP MCQ page to verify Toggle Auto MCQ start, immediate cancel, and browser preservation."""

    def __init__(self, total_questions: int = 5) -> None:
        self.url = "https://learning.ccbp.in/mcq-practice"
        self.total_questions = total_questions
        self.current_idx = 1
        self.selected: dict[int, set[int]] = {}
        self.submitted_questions: list[int] = []
        self.closed = False

    def bring_to_front(self) -> None:
        return None

    def goto(self, url: str, wait_until: str = "domcontentloaded") -> None:
        self.url = url

    def screenshot(self, type: str = "jpeg", quality: int = 60) -> bytes:
        return b"JPEG"

    def is_closed(self) -> bool:
        return self.closed

    def evaluate(self, script: str, arg=None):
        if "visibilityState" in script:
            return True
        if "idMatch" in script or ("ProfileContainer" in script and "pipeMatch" in script):
            return "Student | ID: N26MH01A033"
        if "hasLoginInput" in script and "hasMcqOptions" in script:
            return {"hasProfile": True, "hasPracticeAction": True, "hasPortalControls": True}
        if "isExplicitMcqHeader" in script:
            return "MCQ"
        if "completionPhrases" in script:
            return self.current_idx > self.total_questions
        if "qNumMatch" in script:
            return f"{min(self.current_idx, self.total_questions)} / {self.total_questions}"
        if "stripDuplicateMathInClone" in script or "questionTextWithBlanks" in script:
            q_txt = f"Question {self.current_idx}: Which option is Correct?"
            return {
                "questionText": q_txt,
                "rawQuestionLength": len(q_txt),
                "paragraphs": [q_txt],
                "codeText": "",
                "options": [
                    {"id": 0, "text": "Correct", "inputType": "radio", "checked": 0 in self.selected.get(self.current_idx, set())},
                    {"id": 1, "text": "Wrong", "inputType": "radio", "checked": 1 in self.selected.get(self.current_idx, set())},
                ],
                "blanks": [],
                "extractionComplete": True,
                "truncated": False,
            }
        if "dispatchEvent(new MouseEvent" in script:
            m = re.search(r'data-bot-opt-id="(\d+)"', script)
            if m:
                self.selected[self.current_idx] = {int(m.group(1))}
            return True
        if "aria-checked" in script and "data-bot-opt-id" in script:
            m = re.search(r'data-bot-opt-id="(\d+)"', script)
            if m:
                return int(m.group(1)) in self.selected.get(self.current_idx, set())
            return False
        if "submitWords" in script and arg is None:
            return {
                "supported": True,
                "submitPresent": True,
                "submitEnabled": bool(self.selected.get(self.current_idx)),
                "submitLabel": "submit",
                "hasNext": False,
                "nextLabel": "",
            }
        if "submitWords" in script and arg == "submit":
            if self.selected.get(self.current_idx):
                self.submitted_questions.append(self.current_idx)
                self.current_idx += 1
                return "submit"
            return None
        if "nextText" in script or "isSubmitted" in script:
            return {"isSubmitted": True, "hasFeedback": True, "hasDisabledSubmit": False}
        return None


class _FakeBrowserContext:
    def __init__(self, tab: _SlowMultiQuestionTab) -> None:
        self.pages = [tab]
        self.closed = False

    def new_page(self):
        return self.pages[0]

    def close(self) -> None:
        self.closed = True


class _FakePlaywrightManager:
    def __init__(self, tab: _SlowMultiQuestionTab) -> None:
        self.ctx = _FakeBrowserContext(tab)
        self.chromium = type(
            "_C",
            (),
            {"launch_persistent_context": lambda _self, *a, **kw: self.ctx},
        )()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


# ---------------------------------------------------------------------------
# 1 & 2. Switch MCQ Mode: Single <-> Auto MCQ + Notification + Persistence
# ---------------------------------------------------------------------------


def test_switch_mcq_mode_single_to_auto_and_back_without_starting_or_stopping(qapp, tmp_path: Path):
    cfg_file = tmp_path / "user_config.json"
    backend = _FakeHotkeyBackend()
    mgr = GlobalShortcutManager(backend=backend)
    worker = BotWorkerThread(poll_interval_s=0.01, use_mock_browser=True, config_file=cfg_file)
    win = MainWindow(
        worker=worker,
        shortcut_manager=mgr,
        config_file=cfg_file,
        install_native_filter=False,
    )
    try:
        _pump(qapp, 0.1)
        notifications: list[tuple[str, str, str]] = []
        worker.notification_emitted.connect(lambda l, t, m: notifications.append((l, t, m)))

        assert worker.current_state.mcq_mode == McqMode.SINGLE
        assert win._dashboard._btn_mode_single.isChecked() is True
        assert win._dashboard._btn_mode_auto.isChecked() is False
        assert "Single MCQ" in win._dashboard._lbl_mcq_status.text()

        switch_id = mgr._registered_ids["switch_mcq_mode"]
        # 1. Single MCQ -> Auto MCQ
        assert mgr.dispatch_hotkey_id(switch_id) is True
        assert _pump_until(
            qapp,
            lambda: worker.current_state.mcq_mode == McqMode.AUTO
            and win._dashboard._btn_mode_auto.isChecked()
            and any("Auto MCQ" in msg for _, _, msg in notifications),
        )

        assert win._dashboard._btn_mode_auto.isChecked() is True
        assert win._dashboard._btn_mode_single.isChecked() is False
        assert "MCQ Mode: Auto MCQ" in win._dashboard._lbl_mcq_status.text()
        assert any("Auto MCQ" in msg for _, _, msg in notifications)
        # Must NOT start or stop any solving workflow
        assert worker.current_state.auto_mcq_running is False
        assert worker.current_state.solver_mode == SolverMode.IDLE
        assert worker.current_state.execution_status == ExecutionStatus.IDLE

        # Saved to config
        assert load_local_config(config_file=cfg_file).mcq_mode == "Auto MCQ"

        # 2. Auto MCQ -> Single MCQ
        notifications.clear()
        assert mgr.dispatch_hotkey_id(switch_id) is True
        assert _pump_until(
            qapp,
            lambda: worker.current_state.mcq_mode == McqMode.SINGLE
            and win._dashboard._btn_mode_single.isChecked()
            and any("Single MCQ" in msg for _, _, msg in notifications),
        )

        assert win._dashboard._btn_mode_single.isChecked() is True
        assert win._dashboard._btn_mode_auto.isChecked() is False
        assert "MCQ Mode: Single MCQ" in win._dashboard._lbl_mcq_status.text()
        assert any("Single MCQ" in msg for _, _, msg in notifications)
        assert worker.current_state.auto_mcq_running is False
        assert worker.current_state.execution_status == ExecutionStatus.IDLE
        assert load_local_config(config_file=cfg_file).mcq_mode == "Single MCQ"

        # Verify persisted mode restores after restart (save Auto MCQ -> reopen MainWindow)
        assert mgr.dispatch_hotkey_id(switch_id) is True
        assert _pump_until(qapp, lambda: worker.current_state.mcq_mode == McqMode.AUTO)
        win.close()
        _pump(qapp, 0.08)

        win2 = MainWindow(
            shortcut_manager=GlobalShortcutManager(backend=_FakeHotkeyBackend()),
            config_file=cfg_file,
            install_native_filter=False,
        )
        try:
            _pump(qapp, 0.1)
            assert win2._worker.current_state.mcq_mode == McqMode.AUTO
            assert win2._dashboard._btn_mode_auto.isChecked() is True
        finally:
            win2.close()
    finally:
        if win.isVisible() or worker.isRunning():
            win.close()


# ---------------------------------------------------------------------------
# 3 & 4 & 7. Toggle Auto MCQ Start/Stop + Cancellation Safety + Emergency Stop All
# ---------------------------------------------------------------------------


def test_toggle_auto_mcq_starts_and_stops_immediately_without_next_submission_or_corrupting_browser(
    qapp, tmp_path: Path
):
    cfg_file = tmp_path / "user_config.json"
    tab = _SlowMultiQuestionTab(total_questions=6)
    pm = _FakePlaywrightManager(tab)
    worker = BotWorkerThread(
        poll_interval_s=0.01,
        use_mock_browser=False,
        gemini_client=_mock_gemini(delay_s=0.06),
        playwright_factory=lambda: pm,
        config_file=cfg_file,
        transition_timeout_s=3.0,
        transition_poll_s=0.02,
    )
    mgr = GlobalShortcutManager(backend=_FakeHotkeyBackend())
    win = MainWindow(
        worker=worker,
        shortcut_manager=mgr,
        config_file=cfg_file,
        install_native_filter=False,
    )
    try:
        _pump(qapp, 0.08)
        # Ensure browser session connected first
        worker.enqueue(CommandType.LAUNCH_BROWSER)
        assert _pump_until(qapp, lambda: worker.current_state.logged_in is True)

        toggle_id = mgr._registered_ids["toggle_auto_mcq"]

        # 3. Start Auto MCQ using Toggle Auto MCQ shortcut
        mgr.dispatch_hotkey_id(toggle_id)
        assert _pump_until(
            qapp,
            lambda: worker.current_state.auto_mcq_running is True
            and "Auto MCQ: Running" in win._dashboard._lbl_mcq_status.text(),
        )
        assert win._dashboard._btn_stop_auto_mcq.isEnabled() is True

        # Wait until at least question 1 is submitted so loop is actively mid-session
        assert _pump_until(qapp, lambda: len(tab.submitted_questions) >= 1, timeout_s=3.0)

        # 4. Stop Auto MCQ using the SAME toggle shortcut
        mgr.dispatch_hotkey_id(toggle_id)
        assert _pump_until(
            qapp,
            lambda: (
                worker.current_state.auto_mcq_running is False
                and worker.current_state.execution_status == ExecutionStatus.STOPPED
            ),
            timeout_s=2.0,
        )
        submitted_at_stop = len(tab.submitted_questions)
        _pump(qapp, 0.25)

        # No subsequent question was selected or submitted after stop, and browser session remained intact
        assert len(tab.submitted_questions) == submitted_at_stop
        assert submitted_at_stop < 6
        assert pm.ctx.closed is False
        assert tab.closed is False
        assert worker.current_state.browser_state.value == "Connected"

        # 7. Emergency Stop All shortcut (Ctrl+Shift+X) also cancels Auto MCQ cleanly
        mgr.dispatch_hotkey_id(toggle_id)  # Restart cleanly
        assert _pump_until(qapp, lambda: worker.current_state.auto_mcq_running is True)
        stop_all_id = mgr._registered_ids["stop_all_automation"]
        assert mgr.shortcuts["stop_all_automation"] == "Ctrl+Shift+X"
        mgr.dispatch_hotkey_id(stop_all_id)
        assert _pump_until(
            qapp,
            lambda: (
                worker.current_state.auto_mcq_running is False
                and worker.current_state.execution_status == ExecutionStatus.STOPPED
            ),
            timeout_s=2.0,
        )
        assert pm.ctx.closed is False
    finally:
        win.close()
        _pump(qapp, 0.08)


# ---------------------------------------------------------------------------
# 5. Repeated Keypresses & Single-Keypress Double-Trigger Protection
# ---------------------------------------------------------------------------


def test_repeated_keypresses_and_dual_source_do_not_create_duplicate_workers_or_double_toggle(
    qapp, tmp_path: Path
):
    cfg_file = tmp_path / "user_config.json"
    backend = _FakeHotkeyBackend()
    mgr = GlobalShortcutManager(backend=backend)
    worker = BotWorkerThread(poll_interval_s=0.01, use_mock_browser=True, config_file=cfg_file)
    win = MainWindow(
        worker=worker,
        shortcut_manager=mgr,
        config_file=cfg_file,
        install_native_filter=False,
    )
    try:
        _pump(qapp, 0.1)
        start_calls = {"count": 0}
        orig_run_loop = worker._run_auto_mcq_loop

        def _counting_loop():
            start_calls["count"] += 1
            return orig_run_loop()

        worker._run_auto_mcq_loop = _counting_loop  # type: ignore[method-assign]

        # Spam Toggle Auto MCQ shortcut 5 times in a tight loop while idle (without pumping)
        toggle_id = mgr._registered_ids["toggle_auto_mcq"]
        for _ in range(5):
            mgr.dispatch_hotkey_id(toggle_id)

        assert _pump_until(
            qapp,
            lambda: (
                not worker.current_state.auto_mcq_running
                and worker.current_state.execution_status in (ExecutionStatus.COMPLETED, ExecutionStatus.STOPPED)
            ),
            timeout_s=3.0,
        )
        # Only ONE Auto MCQ run executed; no duplicate workers or overlapping loops
        assert start_calls["count"] == 1

        # Single keypress firing BOTH WM_HOTKEY ('global') and QShortcut ('qshortcut') only switches ONCE
        switch_calls: list[str] = []
        orig_enqueue = worker.enqueue

        def _spy_enqueue(cmd, **kw):
            switch_calls.append(cmd.value)
            return orig_enqueue(cmd, **kw)

        worker.enqueue = _spy_enqueue  # type: ignore[method-assign]
        win._handle_shortcut_action("switch_mcq_mode", source="global")
        win._handle_shortcut_action("switch_mcq_mode", source="qshortcut")
        assert switch_calls == ["toggle_mcq_mode"]
    finally:
        win.close()
        _pump(qapp, 0.08)


# ---------------------------------------------------------------------------
# 6 & 8. Shortcut Conflicts, Migration, UI & Configuration Synchronization
# ---------------------------------------------------------------------------


def test_shortcut_conflicts_legacy_migration_and_ui_config_sync(qapp, tmp_path: Path):
    cfg_file = tmp_path / "user_config.json"

    # Legacy config where toggle_typing held Ctrl+Shift+M must migrate cleanly without stealing Switch MCQ Mode's default
    save_local_config(
        LocalConfig(
            user_name="LegacyUser",
            shortcuts={
                "solve_current": "Ctrl+Shift+Z",
                "toggle_autopilot": "Ctrl+Shift+A",
                "stop_auto_mcq": "Ctrl+Shift+V",
                "stop_all_automation": "Ctrl+Shift+X",
                "toggle_typing": "Ctrl+Shift+M",
                "open_bug_report": "Ctrl+Shift+B",
                "open_gemini_settings": "Ctrl+Shift+K",
                "quit_app": "Ctrl+Shift+Q",
            },
        ),
        config_file=cfg_file,
    )
    migrated = load_local_config(config_file=cfg_file)
    assert migrated.shortcuts["switch_mcq_mode"] == "Ctrl+Shift+M"
    assert migrated.shortcuts["toggle_auto_mcq"] == "Ctrl+Shift+A"
    assert migrated.shortcuts["stop_all_automation"] == "Ctrl+Shift+X"
    assert migrated.shortcuts["toggle_typing"] == "Ctrl+Shift+T"

    # Simulate Windows error 1409 rejecting Ctrl+Shift+M and Ctrl+Shift+A
    backend = _FakeHotkeyBackend(fail_combos={"Ctrl+Shift+M", "Ctrl+Shift+A"})
    mgr = GlobalShortcutManager(backend=backend)
    win = MainWindow(
        shortcut_manager=mgr,
        config_file=cfg_file,
        install_native_filter=False,
    )
    try:
        _pump(qapp, 0.15)

        # Conflicts detected and not falsely reported as globally registered
        assert "switch_mcq_mode" in mgr.conflicts
        assert "toggle_auto_mcq" in mgr.conflicts
        assert mgr.is_globally_registered("switch_mcq_mode") is False
        assert mgr.is_globally_registered("toggle_auto_mcq") is False
        assert mgr.is_globally_registered("stop_all_automation") is True

        # Safe alternatives offered
        alt_switch = mgr.alternatives["switch_mcq_mode"]
        alt_toggle = mgr.alternatives["toggle_auto_mcq"]
        assert alt_switch and alt_switch != "Ctrl+Shift+M"
        assert alt_toggle and alt_toggle != "Ctrl+Shift+A"

        # Settings & Shortcuts views show exact required rows and conflict statuses
        rows_by_action: dict[str, tuple[str, str]] = {}
        for row in range(win._shortcuts_view._table.rowCount()):
            sc_text = win._shortcuts_view._table.item(row, 0).text()
            act_text = win._shortcuts_view._table.item(row, 1).text()
            st_text = win._shortcuts_view._table.item(row, 2).text()
            rows_by_action[act_text] = (sc_text, st_text)

        assert rows_by_action["Switch Single / Auto MCQ"][0] == "Ctrl+Shift+M"
        assert "Conflict" in rows_by_action["Switch Single / Auto MCQ"][1]
        assert rows_by_action["Start / Stop Auto MCQ"][0] == "Ctrl+Shift+A"
        assert "Conflict" in rows_by_action["Start / Stop Auto MCQ"][1]
        assert rows_by_action["Emergency Stop All"] == ("Ctrl+Shift+X", "Global Active")

        # Dashboard buttons remain clickable/functional despite global shortcut conflicts
        assert win._dashboard._btn_mode_single.isEnabled() is True
        assert win._dashboard._btn_mode_auto.isEnabled() is True
        win._dashboard._btn_mode_auto.click()
        assert _pump_until(qapp, lambda: win._worker.current_state.mcq_mode == McqMode.AUTO)

        # Accepting fallback updates UI, registers hotkey, and persists to config
        win._settings.shortcut_alternative_accepted.emit("switch_mcq_mode", alt_switch)
        win._settings.shortcut_alternative_accepted.emit("toggle_auto_mcq", alt_toggle)
        _pump(qapp, 0.1)

        assert "switch_mcq_mode" not in mgr.conflicts
        assert "toggle_auto_mcq" not in mgr.conflicts
        assert mgr.is_globally_registered("switch_mcq_mode") is True
        assert mgr.is_globally_registered("toggle_auto_mcq") is True
        assert alt_toggle in win._dashboard._btn_start_auto_mcq.text()

        reloaded = load_local_config(config_file=cfg_file)
        assert reloaded.shortcuts["switch_mcq_mode"] == alt_switch
        assert reloaded.shortcuts["toggle_auto_mcq"] == alt_toggle
        assert reloaded.mcq_mode == "Auto MCQ"
    finally:
        win.close()
        _pump(qapp, 0.08)


def test_action_specs_and_build_main_window_respect_mode_and_shortcut_defaults(qapp, tmp_path: Path):
    cfg_file = tmp_path / "user_config.json"
    save_local_config(LocalConfig(mcq_mode="Auto MCQ"), config_file=cfg_file)

    labels = {s.action_id: s.label for s in ACTION_SPECS}
    assert labels["switch_mcq_mode"] == "Switch Single / Auto MCQ"
    assert labels["toggle_auto_mcq"] == "Start / Stop Auto MCQ"
    assert labels["stop_all_automation"] == "Emergency Stop All"
    assert DEFAULT_SHORTCUTS["switch_mcq_mode"] == "Ctrl+Shift+M"
    assert DEFAULT_SHORTCUTS["toggle_auto_mcq"] == "Ctrl+Shift+A"
    assert DEFAULT_SHORTCUTS["stop_all_automation"] == "Ctrl+Shift+X"

    win = build_main_window(live=False, config_file=cfg_file)
    try:
        _pump(qapp, 0.12)
        assert win._worker.current_state.mcq_mode == McqMode.AUTO
        assert win._dashboard._btn_mode_auto.isChecked() is True
    finally:
        win.close()
        _pump(qapp, 0.08)
