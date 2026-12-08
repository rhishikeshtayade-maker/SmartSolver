"""Comprehensive MCQ Engine, Code-Output, Classifier, Gemini Optimization & State Isolation Test Suite.

Covers 25 deterministic test scenarios across:
1. Observed learning.ccbp.in Python list/range code-output bug (`[11, 12, 13]` with textarea + Skip/Submit)
2. Python loops, nested loops (with indentation/whitespace), string slicing, dicts, function outputs
3. Code trace & output prediction questions
4. Code + MCQ options (classified as option selection rather than free-text output)
5. ACE/code-editor vs `<pre>/<code>` extraction & boilerplate filtering
6. Fill-in-the-blank: single blank, multiple/named blanks, whitespace preservation, count mismatch rejection
7. Single-choice MCQ, Multiple-choice MCQ, True/False, Numerical, Mathematical Expression, Generic Text Answer
8. Low-confidence/ambiguous Review fallback, malformed JSON 1-shot repair retry & double-malformed rejection
9. Missing options/incomplete DOM extraction, Gemini timeout & 401/403 auth fast-fail, responseMimeType
10. Worker duplicate-request prevention, Coding->MCQ stale status isolation, operation IDs & failure stages
11. `_EXTRACT_MCQ_JS` Python escape cleanliness & regex blank placeholder verification
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pytest

from smartsolver.ai.gemini import GeminiClient, GeminiConfig
from smartsolver.ai.parsers import parse_ai_json, validate_typed_response_payload
from smartsolver.browser.mcq_dom import (
    _EXTRACT_MCQ_JS,
    compute_question_fingerprint,
    fill_input_blanks,
)
from smartsolver.solvers.classifier import QuestionType, classify_question, extract_code_evidence
from smartsolver.solvers.mcq import apply_reviewed_mcq_selection, solve_mcq_or_fill_blank
from smartsolver.state import AppState, CommandType, ExecutionStatus, PageType, SolverMode
from smartsolver.ui.dashboard_view import DashboardView
from smartsolver.worker import BotWorkerThread


_QT_APP: QApplication | None = None


def _ensure_qt_app() -> QApplication:
    global _QT_APP
    if _QT_APP is None:
        _QT_APP = QApplication.instance() or QApplication([])
    return _QT_APP


class _HttpResp:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


def _gemini_ok_payload(text_obj: dict | str, finish_reason: str = "STOP") -> dict:
    txt = json.dumps(text_obj) if isinstance(text_obj, dict) else str(text_obj)
    return {
        "candidates": [
            {
                "content": {"parts": [{"text": txt}]},
                "finishReason": finish_reason,
            }
        ]
    }


class _MockMouse:
    def __init__(self) -> None:
        self.clicks: list[tuple[float, float]] = []

    def click(self, x: float, y: float) -> None:
        self.clicks.append((x, y))


class _MockKeyboard:
    def __init__(self) -> None:
        self.pressed: list[str] = []
        self.inserted: list[str] = []

    def press(self, key: str) -> None:
        self.pressed.append(key)

    def insert_text(self, text: str) -> None:
        self.inserted.append(text)


class _MockLocator:
    def __init__(self, tab: "_MockMcqTab", selector: str) -> None:
        self._tab = tab
        self._selector = selector
        self.first = self

    def count(self) -> int:
        if "data-bot-opt-id" in self._selector:
            m = re.search(r'data-bot-opt-id="(\d+)"', self._selector)
            if m:
                oid = int(m.group(1))
                return 1 if any(int(o["id"]) == oid for o in self._tab.dom_data.get("options", [])) else 0
        if "data-bot-blank-id" in self._selector:
            m = re.search(r'data-bot-blank-id="(\d+)"', self._selector)
            if m:
                bid = int(m.group(1))
                return 1 if any(int(b["id"]) == bid for b in self._tab.dom_data.get("blanks", [])) else 0
        return 1

    def scroll_into_view_if_needed(self, timeout: int = 1000) -> None:
        return None

    def click(self, timeout: int = 1000) -> None:
        if "data-bot-opt-id" in self._selector:
            m = re.search(r'data-bot-opt-id="(\d+)"', self._selector)
            if m:
                self._tab.selected_option_ids.add(int(m.group(1)))
        if "data-bot-blank-id" in self._selector:
            m = re.search(r'data-bot-blank-id="(\d+)"', self._selector)
            if m:
                self._tab._focused_blank_id = int(m.group(1))
        self._tab.locator_clicks.append(self._selector)

    def locator(self, _sub: str) -> "_MockLocator":
        return self


class _MockMcqTab:
    """Minimal Playwright Page mock faithful to mcq_dom helper evaluations."""

    def __init__(self, dom_data: dict, url: str = "https://learning.ccbp.in/mcq/q1") -> None:
        self.url = url
        self.dom_data = dom_data
        self.mouse = _MockMouse()
        self.keyboard = _MockKeyboard()
        self.locator_clicks: list[str] = []
        self.selected_option_ids: set[int] = set()
        self.filled_values: dict[int, str] = {}
        self.submit_clicks: list[str] = []
        self._focused_blank_id: int = 0
        self.evaluate_calls: list[str] = []

    def locator(self, selector: str) -> _MockLocator:
        return _MockLocator(self, selector)

    def screenshot(self, **_kwargs) -> bytes:
        return b"\x89PNG\r\n\x1a\n"

    def evaluate(self, script: str, arg=None):
        self.evaluate_calls.append(script[:80])
        if "document.querySelectorAll('[data-bot-opt-id]').forEach" in script and "explicitBlankPlaceholderMatches" in script:
            return dict(self.dom_data)
        if "const blanks = Array.from(document.querySelectorAll('[data-bot-blank-id]'))" in script:
            return any(str(v).strip() for v in self.filled_values.values())
        if "const opts = Array.from(document.querySelectorAll('[data-bot-opt-id]'))" in script:
            return bool(self.selected_option_ids)
        if isinstance(arg, list) and len(arg) == 2 and isinstance(arg[0], int) and isinstance(arg[1], str) and "data-bot-blank-id" in script:
            self.filled_values[int(arg[0])] = str(arg[1])
            return True
        if "el.scrollIntoView" in script and "cx:" in script:
            m = re.search(r'data-bot-opt-id="(\d+)"', script)
            if m:
                oid = int(m.group(1))
                opt = next((o for o in self.dom_data.get("options", []) if int(o["id"]) == oid), None)
                if not opt:
                    return None
                return {"cx": 160.0, "cy": 240.0 + oid * 44.0, "radioX": 80.0}
        if "is_option_selected" in script or ("data-bot-opt-id" in script and "aria-checked" in script and "inner.checked" in script):
            m = re.search(r'data-bot-opt-id="(\d+)"', script)
            if m:
                oid = int(m.group(1))
                opt = next((o for o in self.dom_data.get("options", []) if int(o["id"]) == oid), None)
                return oid in self.selected_option_ids or bool(opt and opt.get("selected"))
        if "data-bot-opt-id" in script and "dispatchEvent" in script:
            m = re.search(r'data-bot-opt-id="(\d+)"', script)
            if m:
                self.selected_option_ids.add(int(m.group(1)))
            return True
        if "window.location.href" in script:
            return {"url": self.url, "hasAce": False, "hasOptions": bool(self.dom_data.get("options")), "textSample": self.dom_data.get("questionText", "")[:200]}
        if "button" in script and "submit" in script.lower():
            self.submit_clicks.append("submit")
            return None
        return None


def _make_gemini(responses: list[dict | str | Exception]) -> tuple[GeminiClient, list[dict]]:
    captured_requests: list[dict] = []
    queue_items = list(responses)

    def _transport(req: urllib.request.Request, _timeout: float):
        body = json.loads(req.data.decode("utf-8")) if req.data else {}
        captured_requests.append({"url": req.full_url, "body": body})
        nxt = queue_items.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return _HttpResp(_gemini_ok_payload(nxt))

    cfg = GeminiConfig(api_key="test-key-123", retry_sleep_s=0.0)
    client = GeminiClient(config=cfg, transport=_transport)
    client.active_model = "gemini-2.5-flash"
    client.best_working_models = ["gemini-2.5-flash"]
    return client, captured_requests


# ---------------------------------------------------------------------------
# 1-8: Code Output, Trace, and Output Prediction Cases (Non-FITB!)
# ---------------------------------------------------------------------------

def test_observed_python_range_list_code_output_with_textarea():
    """Exact bug regression: Python loop list_val + range(11, 14) with single textarea + Skip/Submit."""
    dom = {
        "questionText": "What will be the output of the given Python code?",
        "rawQuestionLength": 52,
        "headings": [],
        "paragraphs": ["What will be the output of the given Python code?"],
        "codeText": "list_val = []\n\nfor val in range(11, 14):\n    list_val.append(val)\n\nprint(list_val)",
        "codeBlocks": ["list_val = []\n\nfor val in range(11, 14):\n    list_val.append(val)\n\nprint(list_val)"],
        "codeSources": [{"source": "pre_code", "code": "list_val = []\n\nfor val in range(11, 14):\n    list_val.append(val)\n\nprint(list_val)"}],
        "editorReferenced": False,
        "tables": [],
        "options": [],
        "blanks": [
            {
                "id": 0,
                "tagName": "textarea",
                "inputType": "textarea",
                "name": "",
                "domId": "answer-box",
                "ariaLabel": "Type your answer",
                "placeholder": "Enter your answer",
                "value": "",
                "inQuestionContainer": False,
            }
        ],
        "answerWidgets": [
            {
                "id": 0,
                "tagName": "textarea",
                "inputType": "textarea",
                "name": "",
                "domId": "answer-box",
                "ariaLabel": "Type your answer",
                "placeholder": "Enter your answer",
                "value": "",
                "inQuestionContainer": False,
            }
        ],
        "explicitBlankPlaceholderCount": 0,
        "isMultiSelect": False,
        "hasImage": False,
    }
    tab = _MockMcqTab(dom)
    gemini, reqs = _make_gemini([
        {
            "question_type": "CODE_OUTPUT",
            "answer": "[11, 12, 13]",
            "reasoning_summary": "range(11, 14) yields 11, 12, 13 appended to list_val.",
            "confidence": 0.99,
            "ambiguity_detected": False,
            "needs_manual_review": False,
            "fill_values": [],
        }
    ])

    cls = classify_question(dom)
    assert cls.question_type == QuestionType.CODE_OUTPUT
    assert not cls.is_fill_in_blank

    res = solve_mcq_or_fill_blank(tab, gemini, confirm_submit=False)
    assert res.ok is True, f"Expected success, got failure: {res.error}"
    assert res.question_type == "CODE_OUTPUT"
    assert res.fill_values == ["[11, 12, 13]"]
    assert tab.filled_values[0] == "[11, 12, 13]"
    assert not tab.submit_clicks  # Review/pending confirmation default
    assert reqs[0]["body"]["generationConfig"]["responseMimeType"] == "application/json"


def test_python_loop_accumulator_code_output():
    dom = {
        "questionText": "Predict the output of the following Python snippet.",
        "paragraphs": ["Predict the output of the following Python snippet."],
        "codeBlocks": ["total = 0\nfor i in range(1, 5):\n    if i % 2 == 0:\n        total += i\nprint(total)"],
        "codeSources": [{"source": "pre_code", "code": "total = 0\nfor i in range(1, 5):\n    if i % 2 == 0:\n        total += i\nprint(total)"}],
        "options": [],
        "answerWidgets": [{"id": 0, "tagName": "textarea", "inputType": "textarea", "inQuestionContainer": False}],
        "explicitBlankPlaceholderCount": 0,
    }
    tab = _MockMcqTab(dom)
    gemini, _ = _make_gemini([
        {"question_type": "CODE_OUTPUT", "answer": "6", "reasoning": "Even values 2 and 4 sum to 6.", "confidence": 0.98}
    ])
    res = solve_mcq_or_fill_blank(tab, gemini)
    assert res.ok is True
    assert res.question_type == "CODE_OUTPUT"
    assert tab.filled_values[0] == "6"


def test_nested_loop_preserves_multiline_indentation_whitespace():
    dom = {
        "questionText": "What will be the output of the Python nested loop?",
        "paragraphs": ["What will be the output of the Python nested loop?"],
        "codeBlocks": ["for i in range(2):\n    for j in range(2):\n        print(f'  {i},{j}')"],
        "codeSources": [{"source": "pre_code", "code": "for i in range(2):\n    for j in range(2):\n        print(f'  {i},{j}')"}],
        "options": [],
        "answerWidgets": [{"id": 0, "tagName": "textarea", "inputType": "textarea", "inQuestionContainer": False}],
        "explicitBlankPlaceholderCount": 0,
    }
    expected_out = "  0,0\n  0,1\n  1,0\n  1,1"
    tab = _MockMcqTab(dom)
    gemini, _ = _make_gemini([
        {"question_type": "CODE_OUTPUT", "answer": expected_out, "reasoning": "Nested 2x2 loop", "confidence": 0.95}
    ])
    res = solve_mcq_or_fill_blank(tab, gemini)
    assert res.ok is True
    # Leading spaces MUST NOT be stripped for CODE_OUTPUT!
    assert tab.filled_values[0] == expected_out


def test_string_slicing_code_output():
    dom = {
        "questionText": "What does the following Python code print?",
        "paragraphs": ["What does the following Python code print?"],
        "codeBlocks": ['s = "NxtWave"\nprint(s[1:5])'],
        "codeSources": [{"source": "pre_code", "code": 's = "NxtWave"\nprint(s[1:5])'}],
        "options": [],
        "answerWidgets": [{"id": 0, "tagName": "textarea", "inputType": "textarea", "inQuestionContainer": False}],
        "explicitBlankPlaceholderCount": 0,
    }
    tab = _MockMcqTab(dom)
    gemini, _ = _make_gemini([{"question_type": "CODE_OUTPUT", "answer": "xtWa", "confidence": 0.99}])
    res = solve_mcq_or_fill_blank(tab, gemini)
    assert res.ok is True
    assert tab.filled_values[0] == "xtWa"


def test_dictionary_operations_code_output():
    dom = {
        "questionText": "Write the output of the Python dictionary code.",
        "paragraphs": ["Write the output of the Python dictionary code."],
        "codeBlocks": ['d = {"a": 1}\nd["b"] = d.get("a", 0) + 2\nprint(d)'],
        "codeSources": [{"source": "pre_code", "code": 'd = {"a": 1}\nd["b"] = d.get("a", 0) + 2\nprint(d)'}],
        "options": [],
        "answerWidgets": [{"id": 0, "tagName": "textarea", "inputType": "textarea", "inQuestionContainer": False}],
        "explicitBlankPlaceholderCount": 0,
    }
    tab = _MockMcqTab(dom)
    gemini, _ = _make_gemini([{"question_type": "CODE_OUTPUT", "answer": "{'a': 1, 'b': 3}", "confidence": 0.96}])
    res = solve_mcq_or_fill_blank(tab, gemini)
    assert res.ok is True
    assert tab.filled_values[0] == "{'a': 1, 'b': 3}"


def test_function_return_print_code_output():
    dom = {
        "questionText": "What is the output of this Python function call?",
        "paragraphs": ["What is the output of this Python function call?"],
        "codeBlocks": ["def calc(x, y=2):\n    return x * y + 1\nprint(calc(3))"],
        "codeSources": [{"source": "pre_code", "code": "def calc(x, y=2):\n    return x * y + 1\nprint(calc(3))"}],
        "options": [],
        "answerWidgets": [{"id": 0, "tagName": "input", "inputType": "text", "inQuestionContainer": False}],
        "explicitBlankPlaceholderCount": 0,
    }
    tab = _MockMcqTab(dom)
    gemini, _ = _make_gemini([{"question_type": "CODE_OUTPUT", "answer": "7", "confidence": 0.99}])
    res = solve_mcq_or_fill_blank(tab, gemini)
    assert res.ok is True
    assert res.question_type == "CODE_OUTPUT"
    assert tab.filled_values[0] == "7"


def test_code_trace_classification_and_solve():
    dom = {
        "questionText": "Trace the execution and find the value of count after iteration 2.",
        "paragraphs": ["Trace the execution and find the value of count after iteration 2."],
        "codeBlocks": ["count = 1\nfor k in [2, 3, 4]:\n    count *= k"],
        "codeSources": [{"source": "pre_code", "code": "count = 1\nfor k in [2, 3, 4]:\n    count *= k"}],
        "options": [],
        "answerWidgets": [{"id": 0, "tagName": "textarea", "inputType": "textarea", "inQuestionContainer": False}],
        "explicitBlankPlaceholderCount": 0,
    }
    cls = classify_question(dom)
    assert cls.question_type == QuestionType.CODE_TRACE
    tab = _MockMcqTab(dom)
    gemini, _ = _make_gemini([{"question_type": "CODE_TRACE", "answer": "6", "confidence": 0.93}])
    res = solve_mcq_or_fill_blank(tab, gemini)
    assert res.ok is True
    assert res.question_type == "CODE_TRACE"
    assert tab.filled_values[0] == "6"


def test_generic_output_prediction_classification():
    dom = {
        "questionText": "What does this snippet display on execution?",
        "paragraphs": ["What does this snippet display on execution?"],
        "codeBlocks": ["let x = 5;\nconsole.log(x ** 2);"],
        "codeSources": [{"source": "pre_code", "code": "let x = 5;\nconsole.log(x ** 2);"}],
        "options": [],
        "answerWidgets": [{"id": 0, "tagName": "textarea", "inputType": "textarea", "inQuestionContainer": False}],
        "explicitBlankPlaceholderCount": 0,
    }
    cls = classify_question(dom)
    assert cls.question_type in (QuestionType.OUTPUT_PREDICTION, QuestionType.CODE_OUTPUT)
    tab = _MockMcqTab(dom)
    gemini, _ = _make_gemini([{"question_type": cls.question_type.value, "answer": "25", "confidence": 0.97}])
    res = solve_mcq_or_fill_blank(tab, gemini)
    assert res.ok is True
    assert tab.filled_values[0] == "25"


# ---------------------------------------------------------------------------
# 9-10: Code + Options & ACE Editor Extraction Evidence
# ---------------------------------------------------------------------------

def test_code_with_mcq_options_prioritizes_single_choice():
    dom = {
        "questionText": "What will be the output of the given Python code?",
        "paragraphs": ["What will be the output of the given Python code?"],
        "codeBlocks": ["print(len([10, 20, 30]))"],
        "codeSources": [{"source": "pre_code", "code": "print(len([10, 20, 30]))"}],
        "options": [
            {"id": 0, "domIndex": 0, "label": "A.", "text": "2", "rawText": "A. 2", "inputType": "radio"},
            {"id": 1, "domIndex": 1, "label": "B.", "text": "3", "rawText": "B. 3", "inputType": "radio"},
            {"id": 2, "domIndex": 2, "label": "C.", "text": "30", "rawText": "C. 30", "inputType": "radio"},
        ],
        "answerWidgets": [],
        "explicitBlankPlaceholderCount": 0,
    }
    cls = classify_question(dom)
    assert cls.question_type in (QuestionType.CODE_OUTPUT, QuestionType.SINGLE_CHOICE)
    assert cls.has_options is True
    assert not cls.expects_free_text_answer
    tab = _MockMcqTab(dom)
    gemini, _ = _make_gemini([
        {
            "question_type": "SINGLE_CHOICE",
            "selected_option_ids": [1],
            "selected_option_texts": ["3"],
            "confidence": 0.99,
        }
    ])
    res = solve_mcq_or_fill_blank(tab, gemini)
    assert res.ok is True
    assert res.selected_ids == [1]


def test_ace_editor_extraction_and_boilerplate_filtering():
    data_pre_and_ace = {
        "codeBlocks": ["x = 1\ny = 2\nprint(x + y)", "# Write your code here"],
        "codeSources": [
            {"source": "pre_code", "code": "x = 1\ny = 2\nprint(x + y)"},
            {"source": "ace_editor", "code": "# Write your code here"},
        ],
        "editorReferenced": False,
    }
    blocks, sources = extract_code_evidence(data_pre_and_ace)
    assert blocks == ["x = 1\ny = 2\nprint(x + y)"]
    assert sources == ["pre_code"]

    data_ace_referenced = {
        "codeBlocks": ["a = [1, 2]\nprint(a * 2)"],
        "codeSources": [{"source": "ace_editor", "code": "a = [1, 2]\nprint(a * 2)"}],
        "editorReferenced": True,
    }
    blocks2, sources2 = extract_code_evidence(data_ace_referenced)
    assert blocks2 == ["a = [1, 2]\nprint(a * 2)"]
    assert sources2 == ["ace_editor"]


# ---------------------------------------------------------------------------
# 11-13: Fill-in-the-Blank Variants & Whitespace / Count Validation
# ---------------------------------------------------------------------------

def test_single_fill_in_the_blank():
    dom = {
        "questionText": "Fill in the blank: The [___BLANK_0___] statement exits a loop early.",
        "paragraphs": ["Fill in the blank: The [___BLANK_0___] statement exits a loop early."],
        "codeBlocks": [],
        "options": [],
        "blanks": [{"id": 0, "tagName": "input", "inputType": "text", "inQuestionContainer": True}],
        "answerWidgets": [{"id": 0, "tagName": "input", "inputType": "text", "inQuestionContainer": True}],
        "explicitBlankPlaceholderCount": 1,
    }
    cls = classify_question(dom)
    assert cls.question_type == QuestionType.FILL_IN_THE_BLANK
    tab = _MockMcqTab(dom)
    gemini, _ = _make_gemini([{"question_type": "FILL_IN_THE_BLANK", "fill_values": ["break"], "confidence": 0.99}])
    res = solve_mcq_or_fill_blank(tab, gemini)
    assert res.ok is True
    assert tab.filled_values[0] == "break"


def test_multiple_named_blanks_and_whitespace_preservation():
    dom = {
        "questionText": "Complete the Python loop:\n[___BLANK_0___] i in [___BLANK_1___](3):\n    print(i)",
        "paragraphs": ["Complete the Python loop:"],
        "codeBlocks": [],
        "options": [],
        "blanks": [
            {"id": 0, "tagName": "input", "inputType": "text", "name": "kw_loop", "inQuestionContainer": True},
            {"id": 1, "tagName": "input", "inputType": "text", "name": "fn_seq", "inQuestionContainer": True},
        ],
        "answerWidgets": [
            {"id": 0, "tagName": "input", "inputType": "text", "name": "kw_loop", "inQuestionContainer": True},
            {"id": 1, "tagName": "input", "inputType": "text", "name": "fn_seq", "inQuestionContainer": True},
        ],
        "explicitBlankPlaceholderCount": 2,
    }
    tab = _MockMcqTab(dom)
    gemini, _ = _make_gemini([
        {
            "question_type": "FILL_IN_THE_BLANK",
            "blanks": {"kw_loop": "for", "fn_seq": "range"},
            "confidence": 0.97,
        }
    ])
    res = solve_mcq_or_fill_blank(tab, gemini)
    assert res.ok is True
    assert tab.filled_values == {0: "for", 1: "range"}

    # Verify fill_input_blanks preserve_whitespace=True keeps exact leading/trailing spaces
    assert fill_input_blanks(tab, ["  a  ", "  b  "], preserve_whitespace=True) is True
    assert tab.filled_values == {0: "  a  ", 1: "  b  "}


def test_fill_in_the_blank_count_mismatch_rejected():
    parsed = {"question_type": "FILL_IN_THE_BLANK", "fill_values": ["only_one"]}
    widgets = [{"id": 0, "name": "b0"}, {"id": 1, "name": "b1"}]
    ok, _, err = validate_typed_response_payload(
        parsed,
        expected_type="FILL_IN_THE_BLANK",
        num_options=0,
        has_widgets=True,
        widgets=widgets,
    )
    assert ok is False
    assert "expected 2 blank" in err.lower()


# ---------------------------------------------------------------------------
# 14-19: Single Choice, Multi Choice, True/False, Numerical, Math, Text Answer
# ---------------------------------------------------------------------------

def test_single_choice_mcq_and_multiple_choice_mcq():
    dom_single = {
        "questionText": "Which data structure uses LIFO order?",
        "paragraphs": ["Which data structure uses LIFO order?"],
        "options": [
            {"id": 0, "domIndex": 0, "label": "A", "text": "Queue", "inputType": "radio"},
            {"id": 1, "domIndex": 1, "label": "B", "text": "Stack", "inputType": "radio"},
        ],
        "answerWidgets": [],
    }
    tab1 = _MockMcqTab(dom_single)
    gem1, _ = _make_gemini([
        {"question_type": "SINGLE_CHOICE", "selected_option_ids": [1], "selected_option_texts": ["Stack"], "confidence": 0.99}
    ])
    res1 = solve_mcq_or_fill_blank(tab1, gem1)
    assert res1.ok is True and res1.selected_ids == [1]

    dom_multi = {
        "questionText": "Select all immutable Python types:",
        "paragraphs": ["Select all immutable Python types:"],
        "isMultiSelect": True,
        "options": [
            {"id": 0, "domIndex": 0, "label": "A", "text": "tuple", "inputType": "checkbox"},
            {"id": 1, "domIndex": 1, "label": "B", "text": "list", "inputType": "checkbox"},
            {"id": 2, "domIndex": 2, "label": "C", "text": "str", "inputType": "checkbox"},
        ],
        "answerWidgets": [],
    }
    assert classify_question(dom_multi).question_type == QuestionType.MULTIPLE_CHOICE
    tab2 = _MockMcqTab(dom_multi)
    gem2, _ = _make_gemini([
        {"question_type": "MULTIPLE_CHOICE", "selected_option_ids": [2, 0], "selected_option_texts": ["str", "tuple"], "confidence": 0.96}
    ])
    res2 = solve_mcq_or_fill_blank(tab2, gem2)
    assert res2.ok is True
    assert sorted(res2.selected_ids) == [0, 2]


def test_true_false_numerical_math_and_text_answer_types():
    # True / False
    dom_tf = {
        "questionText": "State whether the statement is True or False: Tuples in Python are immutable.",
        "paragraphs": ["Tuples in Python are immutable."],
        "options": [
            {"id": 0, "domIndex": 0, "label": "", "text": "True", "inputType": "radio"},
            {"id": 1, "domIndex": 1, "label": "", "text": "False", "inputType": "radio"},
        ],
        "answerWidgets": [],
    }
    assert classify_question(dom_tf).question_type == QuestionType.TRUE_FALSE
    tab_tf = _MockMcqTab(dom_tf)
    gem_tf, _ = _make_gemini([{"question_type": "TRUE_FALSE", "selected_option_ids": [0], "selected_option_texts": ["True"], "confidence": 0.99}])
    assert solve_mcq_or_fill_blank(tab_tf, gem_tf).selected_ids == [0]

    # Numerical
    dom_num = {
        "questionText": "Calculate the total number of elements in a 3x4 matrix.",
        "paragraphs": ["Calculate the total number of elements in a 3x4 matrix."],
        "options": [],
        "answerWidgets": [{"id": 0, "tagName": "input", "inputType": "number", "inQuestionContainer": False}],
    }
    assert classify_question(dom_num).question_type == QuestionType.NUMERICAL
    tab_num = _MockMcqTab(dom_num)
    gem_num, _ = _make_gemini([{"question_type": "NUMERICAL", "answer": "12", "confidence": 0.99}])
    assert solve_mcq_or_fill_blank(tab_num, gem_num).fill_values == ["12"]

    # Mathematical Expression
    dom_math = {
        "questionText": "Simplify the algebraic expression (x + 1)^2 - x^2.",
        "paragraphs": ["Simplify the algebraic expression (x + 1)^2 - x^2."],
        "options": [
            {"id": 0, "domIndex": 0, "label": "A", "text": "2x + 1", "inputType": "radio"},
            {"id": 1, "domIndex": 1, "label": "B", "text": "x + 1", "inputType": "radio"},
        ],
        "answerWidgets": [],
    }
    assert classify_question(dom_math).question_type == QuestionType.MATHEMATICAL_EXPRESSION
    tab_math = _MockMcqTab(dom_math)
    gem_math, _ = _make_gemini([{"question_type": "MATHEMATICAL_EXPRESSION", "selected_option_ids": [0], "selected_option_texts": ["2x + 1"], "confidence": 0.98}])
    assert solve_mcq_or_fill_blank(tab_math, gem_math).selected_ids == [0]

    # Generic Text Answer
    dom_txt = {
        "questionText": "Name the protocol that translates domain names into IP addresses.",
        "paragraphs": ["Name the protocol that translates domain names into IP addresses."],
        "options": [],
        "answerWidgets": [{"id": 0, "tagName": "textarea", "inputType": "textarea", "inQuestionContainer": False}],
    }
    assert classify_question(dom_txt).question_type == QuestionType.TEXT_ANSWER
    tab_txt = _MockMcqTab(dom_txt)
    gem_txt, _ = _make_gemini([{"question_type": "TEXT_ANSWER", "answer": "DNS", "confidence": 0.95}])
    assert solve_mcq_or_fill_blank(tab_txt, gem_txt).fill_values == ["DNS"]


# ---------------------------------------------------------------------------
# 20-23: Review Fallback, Repair Retry, Missing DOM, Auth Fast-Fail & Timeout
# ---------------------------------------------------------------------------

def test_low_confidence_and_ambiguous_trigger_review_fallback():
    dom = {
        "questionText": "Choose the valid option.",
        "paragraphs": ["Choose the valid option."],
        "options": [
            {"id": 0, "domIndex": 0, "label": "A", "text": "Alpha", "inputType": "radio"},
            {"id": 1, "domIndex": 1, "label": "B", "text": "Beta", "inputType": "radio"},
        ],
        "answerWidgets": [],
    }
    tab = _MockMcqTab(dom)
    gem, _ = _make_gemini([
        {
            "question_type": "SINGLE_CHOICE",
            "selected_option_ids": [0],
            "selected_option_texts": ["Alpha"],
            "confidence": 0.35,  # Below LOW_CONFIDENCE_THRESHOLD (0.55)
            "ambiguity_detected": False,
        }
    ])
    res = solve_mcq_or_fill_blank(tab, gem, confirm_submit=True)
    assert res.ok is False
    assert res.needs_manual_review is True
    assert res.review_only_pending is True
    assert res.failure_stage == "validation"
    assert not tab.submit_clicks


def test_malformed_json_repair_retry_succeeds_then_double_malformed_fails():
    dom = {
        "questionText": "What will be the output of print(2 + 3)?",
        "paragraphs": ["What will be the output of print(2 + 3)?"],
        "codeBlocks": ["print(2 + 3)"],
        "codeSources": [{"source": "pre_code", "code": "print(2 + 3)"}],
        "options": [],
        "answerWidgets": [{"id": 0, "tagName": "textarea", "inputType": "textarea", "inQuestionContainer": False}],
    }
    # 1st attempt malformed JSON, 2nd repair retry valid JSON
    tab1 = _MockMcqTab(dom)
    gem1, reqs1 = _make_gemini([
        "The output is five (not JSON)",
        {"question_type": "CODE_OUTPUT", "answer": "5", "confidence": 0.99},
    ])
    res1 = solve_mcq_or_fill_blank(tab1, gem1)
    assert res1.ok is True
    assert len(reqs1) == 2
    assert "FORMAT REPAIR NOTICE" in json.dumps(reqs1[1]["body"])

    # Both attempts malformed -> fails at parsing stage
    tab2 = _MockMcqTab(dom)
    gem2, reqs2 = _make_gemini(["bad json 1", "still not json 2"])
    res2 = solve_mcq_or_fill_blank(tab2, gem2)
    assert res2.ok is False
    assert res2.failure_stage == "parsing"
    assert len(reqs2) == 2
    assert not tab2.submit_clicks


def test_incomplete_extraction_missing_options_and_inputs_rejected():
    dom = {
        "questionText": "What is the answer to this question?",
        "paragraphs": ["What is the answer to this question?"],
        "options": [],
        "blanks": [],
        "answerWidgets": [],
    }
    tab = _MockMcqTab(dom)
    gem, reqs = _make_gemini([])  # Should not even call Gemini
    res = solve_mcq_or_fill_blank(tab, gem)
    assert res.ok is False
    assert res.failure_stage == "dom_extraction"
    assert len(reqs) == 0


def test_gemini_auth_401_fast_fails_without_retry_and_timeout_returns_review():
    calls = {"count": 0}

    def _auth_fail_transport(_req, _timeout):
        calls["count"] += 1
        raise urllib.error.HTTPError(
            url="https://example.test",
            code=401,
            msg="Unauthorized",
            hdrs=None,
            fp=None,
        )

    client_401 = GeminiClient(config=GeminiConfig(api_key="bad-key", retry_sleep_s=0.0), transport=_auth_fail_transport)
    client_401.active_model = "gemini-2.5-flash"
    client_401.best_working_models = ["gemini-2.5-flash"]
    resp = client_401.call_ai("hello", response_mime_type="application/json")
    assert resp.invalid_key is True
    assert calls["count"] == 1  # Fast-failed immediately

    # Timeout case inside solve_mcq_or_fill_blank
    dom = {
        "questionText": "What is 10 / 2?",
        "paragraphs": ["What is 10 / 2?"],
        "options": [],
        "answerWidgets": [{"id": 0, "tagName": "input", "inputType": "number", "inQuestionContainer": False}],
    }
    tab = _MockMcqTab(dom)
    gem_timeout, _ = _make_gemini([TimeoutError("timed out"), TimeoutError("timed out")])
    res = solve_mcq_or_fill_blank(tab, gem_timeout)
    assert res.ok is False
    assert res.failure_stage == "ai_generation"
    assert res.needs_manual_review is True


# ---------------------------------------------------------------------------
# 24-25: Worker Duplicate Request Prevention, State Isolation & JS Regex Safety
# ---------------------------------------------------------------------------

def test_worker_coding_error_never_leaks_into_mcq_and_duplicate_request_dedup(monkeypatch, tmp_path):
    _ensure_qt_app()

    dom = {
        "questionText": "What will be the output of the given Python code?",
        "paragraphs": ["What will be the output of the given Python code?"],
        "codeBlocks": ["list_val = []\nfor val in range(11, 14):\n    list_val.append(val)\nprint(list_val)"],
        "codeSources": [{"source": "pre_code", "code": "list_val = []\nfor val in range(11, 14):\n    list_val.append(val)\nprint(list_val)"}],
        "options": [],
        "answerWidgets": [{"id": 0, "tagName": "textarea", "inputType": "textarea", "inQuestionContainer": False}],
        "explicitBlankPlaceholderCount": 0,
    }
    tab = _MockMcqTab(dom)
    gem, reqs = _make_gemini([
        {"question_type": "CODE_OUTPUT", "answer": "[11, 12, 13]", "reasoning": "Appends 11, 12, 13.", "confidence": 0.99}
    ])

    worker = BotWorkerThread(
        initial_state=AppState(
            last_testcase_summary="Stale test indicator detected (execution panel did not update after clicking Run); refusing stale pass.",
            coding_error_reason="Stale test indicator detected",
            last_error_reason="Stale test indicator detected",
            active_workflow_kind="CODING",
        ),
        use_mock_browser=False,
        gemini_client=gem,
        config_file=tmp_path / "user_config.json",
    )
    worker._browser_context = object()

    monkeypatch.setattr("smartsolver.worker.get_active_tab", lambda _ctx: tab)
    monkeypatch.setattr(worker, "_refresh_portal_status", lambda: None)
    monkeypatch.setattr("smartsolver.worker.detect_page_type", lambda _tab: PageType.MCQ_PRACTICE)
    monkeypatch.setattr(worker, "_verify_portal_identity_for_automation", lambda _tab, kind="MCQ": (True, "O210123"))
    monkeypatch.setattr(worker, "_authorize_remote_feature", lambda *args, **kwargs: True)

    # First MCQ solve -> triggers 1 Gemini request and clears stale coding error summary
    worker._handle_solve(CommandType.SOLVE_MCQ)
    assert len(reqs) == 1
    assert worker._state.active_workflow_kind == "MCQ"
    assert worker._state.current_operation_id.startswith("op-mcq-")
    assert "Stale test indicator" not in worker._state.last_testcase_summary
    assert "[11, 12, 13]" in worker._state.last_testcase_summary
    assert worker._state.coding_error_reason == ""
    assert worker._state.last_error_reason == ""
    assert worker._state.last_question_type == "CODE_OUTPUT"
    assert worker._state.pending_submit is True

    # DashboardView rendering check: stale Coding text must NOT appear
    dash = DashboardView()
    dash.apply_state(worker._state)
    assert "Stale test indicator" not in dash._lbl_detail.text()
    assert "Op ID: op-mcq-" in dash._lbl_detail.text()
    assert "CODE_OUTPUT" in dash._lbl_detail.text()
    dash.close()
    dash.deleteLater()

    # Duplicate MCQ request on identical unchanged question fingerprint -> zero new Gemini calls, new unique Op ID
    first_op_id = worker._state.current_operation_id
    worker._handle_solve(CommandType.SOLVE_MCQ)
    assert len(reqs) == 1
    assert worker._state.current_operation_id != first_op_id
    assert worker._state.current_operation_id.startswith("op-mcq-")

    # Review-only apply helper verification
    res_review = solve_mcq_or_fill_blank(
        tab,
        _make_gemini([{"question_type": "CODE_OUTPUT", "answer": "[11, 12, 13]", "confidence": 0.99}])[0],
        review_only=True,
    )
    assert res_review.ok is True and res_review.review_only_pending is True
    ok_applied, apply_err = apply_reviewed_mcq_selection(tab, res_review)
    assert ok_applied is True and apply_err == ""
    worker.deleteLater()
    _ensure_qt_app().processEvents()


def test_extract_mcq_js_has_valid_regex_escapes_and_parser_code_fence_safety():
    # Ensure no raw Python backspace control bytes exist inside _EXTRACT_MCQ_JS
    assert "\x08" not in _EXTRACT_MCQ_JS
    assert "(\\[blank\\]" in _EXTRACT_MCQ_JS or "\\[blank\\]" in _EXTRACT_MCQ_JS
    parsed = parse_ai_json('```json\n{"question_type": "CODE_OUTPUT", "answer": "[11, 12, 13]"}\n```')
    assert parsed is not None
    assert parsed["answer"] == "[11, 12, 13]"
    assert compute_question_fingerprint({"questionText": "Q1", "codeText": "print(1)", "options": []}) != ""


def test_dashboard_renders_failure_stage_tag_without_coding_leak():
    app = _ensure_qt_app()
    dash = DashboardView()
    st = AppState(
        active_workflow_kind="MCQ",
        current_operation_id="op-mcq-0007",
        last_question_type="CODE_OUTPUT",
        failure_stage="validation",
        last_error_reason="Invalid model response rejected.",
        coding_operation="Idle",
        last_testcase_summary="Stale test indicator detected",
    )
    dash.apply_state(st)
    assert "Stale test indicator" not in dash._lbl_detail.text()
    assert "Stage: validation" in dash._lbl_detail.text()
    assert "[validation]" in dash._lbl_error_reason.text()
    assert dash._lbl_coding_operation.text() == "Operation: Idle"
    dash.close()
    dash.deleteLater()
    app.processEvents()


def test_confirm_submit_invalidates_cached_mcq_key(monkeypatch, tmp_path):
    app = _ensure_qt_app()
    worker = BotWorkerThread(
        initial_state=AppState(pending_submit=True, pending_submit_kind="MCQ"),
        use_mock_browser=True,
        config_file=tmp_path / "user_config.json",
    )
    worker._cached_mcq_key = ("fp-abc", False)
    worker._cached_mcq_result = object()
    monkeypatch.setattr(worker, "_verify_portal_identity_for_automation", lambda _tab, kind="MCQ": (True, "O210123"))
    monkeypatch.setattr(worker, "_authorize_remote_feature", lambda *args, **kwargs: True)

    worker._handle_confirm_submit()
    assert worker._cached_mcq_key is None
    assert worker._cached_mcq_result is None
    assert worker._state.pending_submit is False
    worker.deleteLater()
    app.processEvents()
