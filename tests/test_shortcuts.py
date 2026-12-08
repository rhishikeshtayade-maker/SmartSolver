"""Tests for global shortcut validation, persistence, customization dialog, and worker dispatch."""

from __future__ import annotations

import json
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication
import pytest

from smartsolver.config import LocalConfig, load_local_config, save_local_config
from smartsolver.shortcuts import (
    ACTION_SPECS,
    DEFAULT_SHORTCUTS,
    GlobalShortcutManager,
    normalize_shortcut,
    sanitize_shortcut_map,
    validate_shortcut,
)
from smartsolver.state import ExecutionStatus, SolverMode, TypingMode
from smartsolver.ui.main_window import MainWindow
from smartsolver.ui.shortcut_dialog import ShortcutCaptureDialog
from smartsolver.worker import BotWorkerThread


class FakeHotkeyBackend:
    """In-memory mock backend tracking register/unregister order and optional failures."""

    def __init__(self, fail_combos: set[str] | None = None) -> None:
        self.registered: dict[int, str] = {}
        self.events: list[tuple[str, int, str]] = []
        self.fail_combos: set[str] = fail_combos or set()

    def register(self, hotkey_id: int, combo: str) -> tuple[bool, str]:
        if combo in self.fail_combos:
            return False, f"Windows rejected shortcut '{combo}' (reserved)."
        self.registered[hotkey_id] = combo
        self.events.append(("register", hotkey_id, combo))
        return True, ""

    def unregister(self, hotkey_id: int) -> None:
        combo = self.registered.pop(hotkey_id, "")
        self.events.append(("unregister", hotkey_id, combo))


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _pump(app: QApplication, sec: float = 0.12) -> None:
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def test_default_shortcuts_mapping():
    assert DEFAULT_SHORTCUTS == {
        "solve_current": "Ctrl+Shift+Z",
        "switch_mcq_mode": "Ctrl+Shift+M",
        "toggle_auto_mcq": "Ctrl+Shift+A",
        "stop_auto_mcq": "Ctrl+Shift+V",
        "toggle_coding_automation": "Ctrl+Shift+G",
        "stop_all_automation": "Ctrl+Shift+X",
        "toggle_typing": "Ctrl+Shift+T",
        "open_bug_report": "Ctrl+Shift+B",
        "open_gemini_settings": "Ctrl+Shift+K",
        "quit_app": "Ctrl+Shift+Q",
    }
    assert len(ACTION_SPECS) == 10


def test_validation_rejects_invalid_dangerous_and_duplicates():
    # Missing modifier
    ok, _ = validate_shortcut("Z")
    assert ok is False

    # Unsupported / empty
    assert validate_shortcut("")[0] is False
    assert validate_shortcut("Win+L")[0] is False

    # Dangerous system shortcuts
    for reserved in ("Alt+F4", "Alt+Tab", "Ctrl+Alt+Delete", "Ctrl+Shift+Escape"):
        ok_r, msg_r = validate_shortcut(reserved)
        assert ok_r is False
        assert "reserved" in msg_r.lower()

    # Duplicate conflict names the existing action
    ok_dup, msg_dup = validate_shortcut(
        "Shift+Ctrl+A", action_id="solve_current", existing=DEFAULT_SHORTCUTS
    )
    assert ok_dup is False
    assert "Start / Stop Auto MCQ" in msg_dup


def test_capture_dialog_captures_and_validates(qapp):
    dlg = ShortcutCaptureDialog(
        action_id="solve_current",
        action_label="Solve Current Question",
        current_shortcut="Ctrl+Shift+Z",
        existing_shortcuts=DEFAULT_SHORTCUTS,
    )
    # Single key without modifier -> rejected, Save disabled
    ev_bad = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_S, Qt.KeyboardModifier.NoModifier, "s")
    dlg.keyPressEvent(ev_bad)
    assert dlg._btn_save.isEnabled() is False

    # Duplicate -> rejected, Save disabled
    ev_dup = QKeyEvent(
        QKeyEvent.Type.KeyPress,
        Qt.Key.Key_A,
        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
    )
    dlg.keyPressEvent(ev_dup)
    assert dlg._btn_save.isEnabled() is False
    assert "Start / Stop Auto MCQ" in dlg._status.text()

    # Valid unique combo -> accepted, Save enabled
    ev_ok = QKeyEvent(
        QKeyEvent.Type.KeyPress,
        Qt.Key.Key_S,
        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
    )
    dlg.keyPressEvent(ev_ok)
    assert dlg._btn_save.isEnabled() is True
    assert dlg.captured_shortcut == "Ctrl+Alt+S"


def test_persistence_save_load_and_invalid_fallback(tmp_path):
    cfg_path = tmp_path / "user_config.json"
    origin_path = tmp_path / ".bot_origin_id"

    custom = dict(DEFAULT_SHORTCUTS)
    custom["solve_current"] = "Ctrl+Alt+S"
    custom["toggle_auto_mcq"] = "Ctrl+Alt+A"

    cfg = LocalConfig(
        user_name="Tester",
        api_key="AIzaSyDoNotLeakInShortcuts123",
        machine_id="TESTMACHINE1",
        shortcuts=custom,
        global_shortcuts_enabled=False,
    )
    assert save_local_config(cfg, config_file=cfg_path) is True

    # Ensure API key is not inside shortcuts map
    raw_json = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert "AIzaSyDoNotLeakInShortcuts123" not in json.dumps(raw_json["shortcuts"])

    loaded = load_local_config(config_file=cfg_path, origin_file=origin_path)
    assert loaded.shortcuts["solve_current"] == "Ctrl+Alt+S"
    assert loaded.shortcuts["toggle_auto_mcq"] == "Ctrl+Alt+A"
    assert loaded.global_shortcuts_enabled is False

    # Corrupt/duplicate shortcuts in file fall back cleanly to defaults
    raw_json["shortcuts"] = {"solve_current": "Z", "toggle_auto_mcq": "Ctrl+Shift+Z"}
    cfg_path.write_text(json.dumps(raw_json), encoding="utf-8")
    sanitized = load_local_config(config_file=cfg_path, origin_file=origin_path)
    assert sanitized.shortcuts == DEFAULT_SHORTCUTS


def test_manager_reregistration_enable_disable_and_failure_rollback():
    backend = FakeHotkeyBackend(fail_combos={"Ctrl+Alt+F9"})
    mgr = GlobalShortcutManager(backend=backend)
    errors = mgr.apply_shortcuts(DEFAULT_SHORTCUTS, enabled=True)
    assert errors == []
    assert len(backend.registered) == len(ACTION_SPECS)

    # Immediate re-registration unregisters old before registering replacement
    old_id = mgr._registered_ids["solve_current"]
    ok, res = mgr.update_single_shortcut("solve_current", "Ctrl+Alt+S")
    assert ok is True and res == "Ctrl+Alt+S"
    assert old_id not in backend.registered
    assert "Ctrl+Alt+S" in backend.registered.values()
    unreg_idx = next(i for i, e in enumerate(backend.events) if e[:2] == ("unregister", old_id))
    reg_idx = next(i for i, e in enumerate(backend.events) if e[0] == "register" and e[2] == "Ctrl+Alt+S")
    assert unreg_idx < reg_idx

    # Registration failure restores previous shortcut and reports error
    reg_errors = []
    mgr.registration_error.connect(reg_errors.append)
    ok_fail, err_msg = mgr.update_single_shortcut("solve_current", "Ctrl+Alt+F9")
    assert ok_fail is False
    assert "rejected" in err_msg.lower()
    assert len(reg_errors) == 1
    assert mgr.shortcuts["solve_current"] == "Ctrl+Alt+S"
    assert "Ctrl+Alt+S" in backend.registered.values()

    # Disable unregisters all; enable re-registers all
    mgr.set_enabled(False)
    assert len(backend.registered) == 0
    mgr.set_enabled(True)
    assert len(backend.registered) == len(ACTION_SPECS)

    mgr.unregister_all()
    assert len(backend.registered) == 0


def test_main_window_shortcuts_reset_dispatch_quit_confirm_and_cleanup(qapp, tmp_path):
    cfg_path = tmp_path / "user_config.json"
    backend = FakeHotkeyBackend()
    mgr = GlobalShortcutManager(backend=backend)
    worker = BotWorkerThread(poll_interval_s=0.01)

    win = MainWindow(
        worker=worker,
        shortcut_manager=mgr,
        config_file=cfg_path,
        install_native_filter=False,
    )
    _pump(qapp, 0.1)

    # Customize -> Reset single -> Reset all
    win._on_shortcut_customized("solve_current", "Ctrl+Alt+S")
    assert mgr.shortcuts["solve_current"] == "Ctrl+Alt+S"
    assert win._settings._shortcut_labels["solve_current"].text() == "Ctrl+Alt+S"

    win._on_shortcut_reset("solve_current")
    assert mgr.shortcuts["solve_current"] == "Ctrl+Shift+Z"

    win._on_shortcut_customized("toggle_typing", "Ctrl+Alt+Y")
    win._on_shortcuts_reset_all()
    assert mgr.shortcuts == DEFAULT_SHORTCUTS

    # Safe dispatch via hotkey ID -> worker commands (no auto-submit!)
    solve_id = mgr._registered_ids["solve_current"]
    assert mgr.dispatch_hotkey_id(solve_id) is True
    _pump(qapp, 0.15)
    assert worker.current_state.pending_submit is True
    assert worker.current_state.solved_count == 0
    win._dashboard._btn_confirm_submit.click()
    _pump(qapp, 0.1)
    assert worker.current_state.solved_count == 1
    assert worker.current_state.pending_submit is False

    typing_id = mgr._registered_ids["toggle_typing"]
    mgr.dispatch_hotkey_id(typing_id)
    _pump(qapp, 0.1)
    assert worker.current_state.typing_mode == TypingMode.LIVE

    auto_id = mgr._registered_ids["toggle_auto_mcq"]
    mgr.dispatch_hotkey_id(auto_id)
    _pump(qapp, 0.08)
    assert worker.current_state.auto_mcq_running or worker.current_state.execution_status == ExecutionStatus.COMPLETED

    # Navigation shortcuts
    bug_id = mgr._registered_ids["open_bug_report"]
    mgr.dispatch_hotkey_id(bug_id)
    assert win._stack.currentIndex() == 1

    # Quit shortcut asks for confirmation; declining keeps window open
    quit_prompts = []
    win._ask_quit_confirmation = lambda: (quit_prompts.append(True), False)[1]
    quit_id = mgr._registered_ids["quit_app"]
    mgr.dispatch_hotkey_id(quit_id)
    assert len(quit_prompts) == 1
    assert worker.isRunning() is True

    # Closing cleans up all registered global shortcuts and stops worker
    win.close()
    assert len(backend.registered) == 0
    assert not worker.isRunning()
