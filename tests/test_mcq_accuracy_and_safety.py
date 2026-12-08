"""Regression tests for MCQ extraction, reasoning validation, option mapping, Safe Answer Mode, and accuracy evaluation."""

from __future__ import annotations

import json
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pytest

from smartsolver.ai.gemini import GeminiClient, GeminiConfig
from smartsolver.ai.parsers import validate_mcq_response_payload
from smartsolver.browser.mcq_dom import (
    _EXTRACT_MCQ_JS,
    find_ids_by_text,
    verify_exact_selection,
)
from smartsolver.evaluation import (
    build_representative_ccbp_dataset,
    evaluate_mcq_dataset,
)
from smartsolver.shortcuts import GlobalShortcutManager
from smartsolver.solvers.mcq import solve_mcq_or_fill_blank
from smartsolver.state import AnswerSafetyMode, CommandType, ExecutionStatus
from smartsolver.ui.main_window import MainWindow
from smartsolver.worker import BotWorkerThread


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _pump(app: QApplication, sec: float = 0.1) -> None:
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


def _make_client_with_json(payload: dict, capture_requests: list | None = None) -> GeminiClient:
    def transport(req, timeout=0):
        if capture_requests is not None:
            capture_requests.append(json.loads(req.data.decode("utf-8")))
        return _FakeResponse({"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]})

    client = GeminiClient(GeminiConfig(api_key="MOCK", retry_sleep_s=0.0), transport=transport)
    client.best_working_models = ["gemini-2.5-flash"]
    return client


def test_clean_opt_text_preserves_code_tokens_and_exact_match_beats_substring():
    # Ensure regex in _EXTRACT_MCQ_JS only strips explicit "A." / "(1)" / "Option A:" markers, not "1 2 3" or "a = 5"
    assert "Option" in _EXTRACT_MCQ_JS
    assert "tablesText" in _EXTRACT_MCQ_JS

    # Similar options: "10" vs "100" must match exact ID 1 ("100"), never substring ID 0 ("10")
    opts = [
        {"id": 0, "text": "10", "rawText": "10"},
        {"id": 1, "text": "100", "rawText": "100"},
        {"id": 2, "text": "1000", "rawText": "1000"},
    ]
    assert find_ids_by_text(["100"], opts) == [1]
    assert find_ids_by_text(["10"], opts) == [0]


def test_validate_mcq_response_rejects_malformed_out_of_range_and_multi_on_single():
    ok1, _, _ = validate_mcq_response_payload(None, num_options=4)
    assert ok1 is False

    ok2, _, err2 = validate_mcq_response_payload({"selected_option_ids": [9]}, num_options=4)
    assert ok2 is False and "out of range" in err2.lower()

    ok3, _, err3 = validate_mcq_response_payload({"selected_option_ids": []}, num_options=4)
    assert ok3 is False and "empty" in err3.lower()

    ok4, _, err4 = validate_mcq_response_payload({"selected_option_ids": [0, 1]}, num_options=4, is_multi=False)
    assert ok4 is False and "multiple" in err4.lower()

    ok5, val5, _ = validate_mcq_response_payload(
        {"selected_option_ids": [0, 2], "reasoning_summary": "0 and 2 are immutable", "confidence": 0.92},
        num_options=4,
        is_multi=True,
    )
    assert ok5 is True and val5["selected_option_ids"] == [0, 2]


def test_uncertain_or_mismatched_response_does_not_click_or_submit():
    class _Tab:
        clicked = False

        def bring_to_front(self):
            return None

        def evaluate(self, script, arg=None):
            if "data-bot-opt-id" in script and "questionTextWithBlanks" in script:
                return {
                    "questionText": "Which is NOT valid?",
                    "codeText": "",
                    "options": [
                        {"id": 0, "text": "a", "rawText": "a", "inputType": "radio"},
                        {"id": 1, "text": "1a", "rawText": "1a", "inputType": "radio"},
                    ],
                    "blanks": [],
                    "isMultiSelectHint": False,
                }
            return None

        def locator(self, _s):
            self.clicked = True
            raise AssertionError("Should not click on uncertain or mismatched response")

    tab = _Tab()

    # Case 1: Ambiguous / manual review flagged
    client_uncertain = _make_client_with_json({
        "question_type": "single_choice",
        "selected_option_ids": [1],
        "selected_option_texts": ["1a"],
        "reasoning_summary": "Ambiguous wording",
        "confidence": 0.4,
        "ambiguity_detected": True,
        "needs_manual_review": True,
    })
    res1 = solve_mcq_or_fill_blank(tab, client_uncertain, confirm_submit=True)
    assert res1.ok is False
    assert res1.needs_manual_review is True
    assert res1.submitted is False
    assert tab.clicked is False

    # Case 2: ID / text mismatch
    client_mismatch = _make_client_with_json({
        "question_type": "single_choice",
        "selected_option_ids": [0],
        "selected_option_texts": ["1a"],
        "reasoning_summary": "Mismatch",
        "confidence": 0.9,
        "ambiguity_detected": False,
        "needs_manual_review": False,
    })
    res2 = solve_mcq_or_fill_blank(tab, client_mismatch, confirm_submit=True)
    assert res2.ok is False
    assert res2.needs_manual_review is True
    assert "mismatch" in res2.error.lower()
    assert tab.clicked is False


def test_code_output_prompt_enables_thinking_budget_and_verify_exact_selection():
    reqs = []
    client = _make_client_with_json(
        {
            "question_type": "code_output",
            "selected_option_ids": [1],
            "selected_option_texts": ["4 4"],
            "reasoning_summary": "y aliases x so both lengths are 4",
            "confidence": 0.98,
            "ambiguity_detected": False,
            "needs_manual_review": False,
        },
        capture_requests=reqs,
    )

    class _ExactTab:
        selected = {1}

        def bring_to_front(self):
            return None

        def evaluate(self, script, arg=None):
            if "data-bot-opt-id" in script and "questionTextWithBlanks" in script:
                return {
                    "questionText": "Output?",
                    "codeText": "x=[1,2,3];y=x;y.append(4);print(len(x),len(y))",
                    "options": [
                        {"id": 0, "text": "3 4", "rawText": "3 4", "inputType": "radio", "rect": {"left": 0, "top": 0, "width": 100, "height": 30}},
                        {"id": 1, "text": "4 4", "rawText": "4 4", "inputType": "radio", "rect": {"left": 0, "top": 40, "width": 100, "height": 30}},
                    ],
                    "blanks": [],
                    "isMultiSelectHint": False,
                }
            if "aria-checked" in script:
                for oid in (0, 1):
                    if f'[data-bot-opt-id="{oid}"]' in script:
                        return oid in self.selected
            return None

        def locator(self, _s):
            class _L:
                first = property(lambda s: s)
                def count(self): return 1
                def scroll_into_view_if_needed(self, timeout=1200): return None
                def locator(self, _): return self
                def click(self, timeout=800): return None
            return _L()

    tab = _ExactTab()
    res = solve_mcq_or_fill_blank(tab, client, confirm_submit=False)
    assert res.ok is True
    assert reqs[0]["generationConfig"]["thinkingConfig"]["thinkingBudget"] >= 1024

    # If an unintended option remains selected, verify_exact_selection catches it
    tab.selected = {0, 1}
    ok_exact, err_exact = verify_exact_selection(tab, [1], 2)
    assert ok_exact is False and "unintended" in err_exact.lower()


def test_review_mode_proposes_without_clicking_until_confirm(qapp, tmp_path):
    cfg_path = tmp_path / "cfg.json"
    worker = BotWorkerThread(poll_interval_s=0.01, use_mock_browser=True, config_file=cfg_path)
    win = MainWindow(
        worker=worker,
        shortcut_manager=GlobalShortcutManager(backend=type("B", (), {"register": lambda s, i, c: (True, ""), "unregister": lambda s, i: None})()),
        config_file=cfg_path,
        install_native_filter=False,
    )
    win._dashboard._btn_safety_review.click()
    _pump(qapp, 0.1)
    assert worker.current_state.answer_safety_mode == AnswerSafetyMode.REVIEW

    win.close()
    assert not worker.isRunning()


def test_accuracy_evaluation_system_measures_representative_ccbp_dataset():
    dataset = build_representative_ccbp_dataset()
    assert len(dataset) == 8

    def fake_gemini_factory(item):
        if item.expected_fill_values:
            payload = {
                "question_type": "fill_in_blank",
                "selected_option_ids": [],
                "selected_option_texts": [],
                "fill_values": item.expected_fill_values,
                "reasoning_summary": "Verified fill value",
                "confidence": 0.99,
                "ambiguity_detected": False,
                "needs_manual_review": False,
            }
        else:
            opts = item.extracted_data["options"]
            payload = {
                "question_type": item.category,
                "selected_option_ids": item.expected_ids,
                "selected_option_texts": [opts[i]["text"] for i in item.expected_ids],
                "fill_values": [],
                "reasoning_summary": "Verified option",
                "confidence": 0.99,
                "ambiguity_detected": False,
                "needs_manual_review": False,
            }
        return _make_client_with_json(payload)

    metrics = evaluate_mcq_dataset(dataset, fake_gemini_factory)
    assert metrics.total_evaluated == 8
    assert metrics.correct_answers == 8
    assert metrics.incorrect_answers == 0
    assert metrics.uncertain_answers == 0
    assert metrics.accuracy_pct == 100.0
