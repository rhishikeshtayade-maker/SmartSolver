"""Regression tests for mathematical MCQ normalization/reconciliation and Windows global shortcut conflict handling."""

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
from smartsolver.browser.mcq_dom import (
    _EXTRACT_MCQ_JS,
    canonicalize_options,
    collapse_math_duplicates,
    math_comparison_variants,
    normalize_for_match,
    normalize_math_expression,
)
from smartsolver.config import load_local_config
from smartsolver.shortcuts import DEFAULT_SHORTCUTS, GlobalShortcutManager
from smartsolver.solvers.mcq import (
    reconcile_option_ids_and_texts,
    solve_mcq_or_fill_blank,
)
from smartsolver.state import CommandType
from smartsolver.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _pump(app: QApplication, sec: float = 0.2) -> None:
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


def _mock_gemini(payload: dict) -> GeminiClient:
    def transport(req, timeout=0):
        return _FakeResponse({"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]})

    c = GeminiClient(GeminiConfig(api_key="MOCK", retry_sleep_s=0.0), transport=transport)
    c.best_working_models = ["gemini-2.5-flash"]
    return c


class _ControlledMathTab:
    def __init__(self, dom_data: dict) -> None:
        self.url = "https://learning.ccbp.in/mcq-practice"
        self._dom_data = dom_data
        self.selected: set[int] = set()
        self.clicked_ids: list[int] = []

    def bring_to_front(self) -> None:
        return None

    def evaluate(self, script: str, arg=None):
        if "stripDuplicateMathInClone" in script or "questionTextWithBlanks" in script:
            return self._dom_data
        if "dispatchEvent(new MouseEvent" in script:
            m = re.search(r'data-bot-opt-id="(\d+)"', script)
            if m:
                oid = int(m.group(1))
                self.selected = {oid}
                self.clicked_ids.append(oid)
            return True
        if "aria-checked" in script and "data-bot-opt-id" in script:
            m = re.search(r'data-bot-opt-id="(\d+)"', script)
            if m:
                return int(m.group(1)) in self.selected
            return False
        return None


class _FakeError1409Backend:
    """Mock hotkey backend simulating Windows error 1409 on specific combos."""

    def __init__(self, conflicted_combos: set[str] | None = None) -> None:
        self.registered: dict[int, str] = {}
        self.conflicted_combos: set[str] = conflicted_combos or set()
        self.events: list[tuple[str, int, str]] = []

    def register(self, hotkey_id: int, combo: str) -> tuple[bool, str]:
        if combo in self.conflicted_combos:
            return (
                False,
                f"Windows rejected shortcut '{combo}' (error 1409: already registered by another app).",
            )
        self.registered[hotkey_id] = combo
        self.events.append(("register", hotkey_id, combo))
        return True, ""

    def unregister(self, hotkey_id: int) -> None:
        combo = self.registered.pop(hotkey_id, "")
        self.events.append(("unregister", hotkey_id, combo))


# ---------------------------------------------------------------------------
# 1. Mathematical MCQ normalization and option reconciliation
# ---------------------------------------------------------------------------


def test_math_reconciliation_affine_cipher_inverse_live_failure_repro():
    raw_options = [
        {"id": 0, "text": "Multiply ciphertext by 7⁺¹ mod 26", "inputType": "radio"},
        {"id": 1, "text": "Multiply ciphertext by 7⁻¹ mod 26", "inputType": "radio"},
        {"id": 2, "text": "Add 7 to ciphertext mod 26", "inputType": "radio"},
        {"id": 3, "text": "Divide ciphertext by 26 mod 7", "inputType": "radio"},
    ]
    canonical = canonicalize_options(raw_options)
    gemini_texts = ["Multiply ciphertext by \n7\n-\n1\nmod\n26\n7\n-\n1\nmod\n26"]

    ok, resolved, reason, err = reconcile_option_ids_and_texts(
        [1], gemini_texts, canonical, is_multi=False
    )
    assert ok is True
    assert resolved == [1]
    assert reason == "ACCEPTED_MATH_NORMALIZED"
    assert err == ""


def test_full_mcq_pipeline_with_math_expression_and_structured_logging():
    q_text = "How do you invert multiplying plaintext by 7 modulo 26 in an affine cipher?"
    dom_data = {
        "questionText": q_text,
        "rawQuestionLength": len(q_text),
        "paragraphs": [q_text],
        "codeText": "",
        "options": [
            {"id": 0, "text": "Multiply ciphertext by 7⁺¹ mod 26", "inputType": "radio", "checked": False},
            {"id": 1, "text": "Multiply ciphertext by 7⁻¹ mod 26", "inputType": "radio", "checked": False},
            {"id": 2, "text": "Multiply ciphertext by 7² mod 26", "inputType": "radio", "checked": False},
            {"id": 3, "text": "Subtract 7 from ciphertext mod 26", "inputType": "radio", "checked": False},
        ],
        "blanks": [],
        "extractionComplete": True,
        "truncated": False,
    }
    gemini = _mock_gemini(
        {
            "selected_option_ids": [1],
            "selected_option_texts": ["Multiply ciphertext by \n7\n-\n1\nmod\n26\n7\n-\n1\nmod\n26"],
            "reasoning_summary": "Multiplicative inverse of 7 modulo 26 is 7^-1 mod 26.",
            "confidence": 0.96,
        }
    )
    tab = _ControlledMathTab(dom_data)
    logs: list[tuple[str, str]] = []

    res = solve_mcq_or_fill_blank(
        tab,
        gemini,
        confirm_submit=False,
        log=lambda lvl, msg: logs.append((lvl, msg)),
    )
    assert res.ok is True
    assert res.selected_ids == [1]
    assert tab.clicked_ids == [1]

    joined_logs = "\n".join(msg for _, msg in logs)
    assert "ACCEPTED_MATH_NORMALIZED" in joined_logs
    assert "orig=" in joined_logs
    assert "norm=" in joined_logs
    assert "gemini_ids=[1]" in joined_logs
    assert "resolved_ids=[1]" in joined_logs


def test_math_normalization_helpers_handle_katex_unicode_latex_and_subscripts():
    assert collapse_math_duplicates("Multiply by \n7\n-\n1\nmod\n26\n7\n-\n1\nmod\n26") == "Multiply by 7 - 1 mod 26"
    assert normalize_math_expression("7\u22121 mod 26") == normalize_math_expression("7-1 mod 26")
    assert normalize_math_expression("7⁻¹ mod 26") == "7^-1 mod 26"
    assert normalize_math_expression("x₁ + x₂") == "x_1 + x_2"
    assert normalize_math_expression(r"3 \times 4 \div 2 \bmod 26") == "3 * 4 / 2 mod 26"
    assert normalize_math_expression(r"\frac{a}{b}") == "(a)/(b)"
    assert normalize_math_expression(r"\frac{a}{b}") == normalize_math_expression("(a)/(b)")

    strict_dom, flat_dom = math_comparison_variants("Multiply ciphertext by 7⁻¹ mod 26")
    strict_gem, flat_gem = math_comparison_variants("Multiply ciphertext by \n7\n-\n1\nmod\n26\n7\n-\n1\nmod\n26")
    assert strict_dom != strict_gem
    assert flat_dom == flat_gem == "multiply ciphertext by 7-1 mod 26"


def test_math_normalization_preserves_mathematical_distinctions_and_rejects_collisions():
    # +1 vs -1 MUST be rejected
    canon_pm = canonicalize_options(
        [
            {"id": 0, "text": "Multiply ciphertext by 7⁺¹ mod 26", "inputType": "radio"},
            {"id": 1, "text": "Multiply ciphertext by 7⁻¹ mod 26", "inputType": "radio"},
        ]
    )
    ok, _, reason, _ = reconcile_option_ids_and_texts(
        [1], ["Multiply ciphertext by 7⁺¹ mod 26"], canon_pm, is_multi=False
    )
    assert ok is False
    assert reason == "REJECTED_CONTRADICTION"

    # Different exponents (10^-2 vs 10^2) MUST be rejected
    canon_exp = canonicalize_options(
        [
            {"id": 0, "text": "10⁻²", "inputType": "radio"},
            {"id": 1, "text": "10²", "inputType": "radio"},
        ]
    )
    ok_exp, _, reason_exp, _ = reconcile_option_ids_and_texts([0], ["10²"], canon_exp, is_multi=False)
    assert ok_exp is False
    assert reason_exp == "REJECTED_CONTRADICTION"

    # Multiplication vs division MUST be rejected
    canon_op = canonicalize_options(
        [
            {"id": 0, "text": "3 * 4 mod 5", "inputType": "radio"},
            {"id": 1, "text": "3 / 4 mod 5", "inputType": "radio"},
        ]
    )
    ok_op, _, reason_op, _ = reconcile_option_ids_and_texts([0], ["3 / 4 mod 5"], canon_op, is_multi=False)
    assert ok_op is False
    assert reason_op == "REJECTED_CONTRADICTION"

    # Collision guard: if BOTH "7⁻¹ mod 26" AND "7 - 1 mod 26" exist as options, flattened match MUST refuse
    canon_collision = canonicalize_options(
        [
            {"id": 0, "text": "7 - 1 mod 26", "inputType": "radio"},
            {"id": 1, "text": "7⁻¹ mod 26", "inputType": "radio"},
        ]
    )
    ok_col, _, reason_col, _ = reconcile_option_ids_and_texts(
        [1], ["7\n-\n1\nmod\n26"], canon_collision, is_multi=False
    )
    assert ok_col is False
    assert reason_col in {"REJECTED_CONTRADICTION", "REJECTED_DUPLICATE_AMBIGUOUS"}


def test_extract_mcq_js_prefers_accessible_mathml_and_removes_visual_duplicates():
    assert "stripDuplicateMathInClone" in _EXTRACT_MCQ_JS
    assert "extractAccessibleText" in _EXTRACT_MCQ_JS
    assert ".katex-mathml" in _EXTRACT_MCQ_JS
    assert "mjx-assistive-mml" in _EXTRACT_MCQ_JS
    assert "'sup'" in _EXTRACT_MCQ_JS
    assert "querySelectorAll('sub')" in _EXTRACT_MCQ_JS
    assert "querySelectorAll('mfrac')" in _EXTRACT_MCQ_JS


def test_normalize_for_match_preserves_caret_distinction():
    assert normalize_for_match("7⁻¹ mod 26") == "7^-1 mod 26"
    assert normalize_for_match("7⁺¹ mod 26") == "7^+1 mod 26"
    assert normalize_for_match("7⁻¹ mod 26") != normalize_for_match("7⁺¹ mod 26")


# ---------------------------------------------------------------------------
# 2. Windows Global Shortcut Conflict (Error 1409), Alternative, and Shutdown
# ---------------------------------------------------------------------------


def test_shortcut_manager_detects_error_1409_tracks_conflict_suggests_alternative_and_clears_on_shutdown():
    backend = _FakeError1409Backend(conflicted_combos={"Ctrl+Shift+X"})
    mgr = GlobalShortcutManager(backend=backend)
    shortcuts = dict(DEFAULT_SHORTCUTS)

    errors = mgr.apply_shortcuts(shortcuts, enabled=True)
    assert len(errors) == 1
    assert "1409" in errors[0]
    assert "stop_all_automation" in mgr.conflicts
    assert mgr.is_globally_registered("stop_all_automation") is False
    assert mgr.is_globally_registered("stop_auto_mcq") is True

    alt = mgr.alternatives.get("stop_all_automation", "")
    assert alt != ""
    assert alt != "Ctrl+Shift+X"
    assert alt not in shortcuts.values()

    # Shutdown cleanup must unregister every live hotkey and clear internal maps
    mgr.unregister_all()
    assert backend.registered == {}
    assert mgr.is_globally_registered("stop_auto_mcq") is False


def test_shortcut_manager_prevents_internal_duplicate_assignment():
    backend = _FakeError1409Backend()
    mgr = GlobalShortcutManager(backend=backend)
    shortcuts = dict(DEFAULT_SHORTCUTS)
    assert mgr.apply_shortcuts(shortcuts, enabled=True) == []

    ok, msg = mgr.update_single_shortcut("stop_all_automation", "Ctrl+Shift+V")
    assert ok is False
    assert "already assigned" in msg.lower()
    # Original shortcut must still remain registered
    assert mgr.is_globally_registered("stop_all_automation") is True


def test_main_window_ui_reflects_conflict_accepts_alternative_persists_and_keeps_stop_all_working(
    qapp, tmp_path: Path
):
    cfg_file = tmp_path / "config.json"
    backend = _FakeError1409Backend(conflicted_combos={"Ctrl+Shift+X"})
    mgr = GlobalShortcutManager(backend=backend)

    win = MainWindow(
        shortcut_manager=mgr,
        config_file=cfg_file,
        install_native_filter=False,
    )
    try:
        _pump(qapp, 0.25)

        # Dashboard Stop All button remains visible, enabled, and honestly reflects in-app/button fallback
        assert win._dashboard._btn_stop_all.isEnabled() is True
        assert "Button / In-App" in win._dashboard._btn_stop_all.text()

        # Shortcuts view columns: ["Shortcut", "Action", "Status", "Behavior"]
        found_conflict_row = False
        for row in range(win._shortcuts_view._table.rowCount()):
            action_cell = win._shortcuts_view._table.item(row, 1).text()
            status_cell = win._shortcuts_view._table.item(row, 2).text()
            if "Emergency Stop All" in action_cell:
                assert "Conflict" in status_cell
                found_conflict_row = True
            elif "Stop Auto MCQ" in action_cell:
                assert status_cell == "Global Active"
        assert found_conflict_row is True

        # Settings view displays conflict and enables alternative button
        alt_btn = win._settings._alt_buttons["stop_all_automation"]
        status_lbl = win._settings._shortcut_status_labels["stop_all_automation"]
        assert "Conflict" in status_lbl.text()
        alt_combo = mgr.alternatives["stop_all_automation"]
        assert alt_combo in alt_btn.text()
        assert alt_btn.isHidden() is False

        # Clicking Stop All button still works despite global shortcut conflict
        sent: list[CommandType] = []
        win._worker.enqueue = lambda cmd, *a, **kw: sent.append(cmd)  # type: ignore[method-assign]
        win._dashboard._btn_stop_all.click()
        assert CommandType.STOP_ALL_AUTOMATION in sent

        # Accepting the suggested alternative resolves the conflict and persists across restart
        win._settings.shortcut_alternative_accepted.emit("stop_all_automation", alt_combo)
        _pump(qapp, 0.1)

        assert "stop_all_automation" not in mgr.conflicts
        assert mgr.is_globally_registered("stop_all_automation") is True
        assert alt_combo in win._dashboard._btn_stop_all.text()

        reloaded = load_local_config(config_file=cfg_file)
        assert reloaded.shortcuts["stop_all_automation"] == alt_combo
    finally:
        win.close()
        _pump(qapp, 0.1)
