"""Tests for long MCQ preservation, Gemini token limits, context completeness, diagnostics, and 20-case evaluation."""

from __future__ import annotations

import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pytest

from smartsolver.ai.gemini import GeminiClient, GeminiConfig
from smartsolver.browser.mcq_dom import _EXTRACT_MCQ_JS, canonicalize_options
from smartsolver.evaluation import (
    build_long_question_dataset,
    evaluate_mcq_dataset,
)
from smartsolver.solvers.mcq import (
    build_long_question_context,
    solve_mcq_or_fill_blank,
)
from smartsolver.ui.logs_view import LogsView


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


def test_extract_mcq_js_has_no_8000_truncation_and_strips_portal_chrome():
    assert "substring(0, 8000)" not in _EXTRACT_MCQ_JS
    assert "rawQuestionLength" in _EXTRACT_MCQ_JS
    assert "extractionComplete" in _EXTRACT_MCQ_JS
    assert "Sidebar" in _EXTRACT_MCQ_JS


def test_long_question_over_11000_chars_preserves_trailing_conditions_and_sections():
    long_intro = "Background details about software engineering and Python collections. " * 170  # ~11,560 chars
    trailing = "IMPORTANT CONDITION AT END: Pick the option that is NOT valid."
    data = {
        "questionText": long_intro + "\n" + trailing,
        "rawQuestionLength": len(long_intro) + 1 + len(trailing),
        "headings": ["MCQ Practice"],
        "paragraphs": [long_intro, trailing],
        "codeBlocks": ["x = 1", "y = 2"],
        "tables": ["ColA | ColB\n1 | 2"],
        "options": [
            {"id": 0, "text": "Opt0", "rawText": "Opt0", "inputType": "radio", "visible": True},
            {"id": 1, "text": "Opt1", "rawText": "Opt1", "inputType": "radio", "visible": True},
        ],
        "blanks": [],
    }
    canon = canonicalize_options(data["options"])
    ctx = build_long_question_context(data, canon, [])
    assert ctx.completeness_ok is True
    assert trailing in ctx.formatted_context
    assert "Code Block 1:" in ctx.formatted_context and "Code Block 2:" in ctx.formatted_context
    assert "Table 1:" in ctx.formatted_context
    assert any("IMPORTANT CONDITION AT END" in c for c in ctx.conditions_and_constraints)
    assert len(ctx.formatted_context) > 11500


def test_gemini_model_limits_discovery_clamping_and_max_tokens_detection():
    reqs = []

    def transport(req, timeout=0):
        if "/models?" in req.full_url:
            return _FakeResponse({
                "models": [
                    {
                        "name": "models/gemini-2.5-flash",
                        "supportedGenerationMethods": ["generateContent"],
                        "inputTokenLimit": 1048576,
                        "outputTokenLimit": 8192,
                    }
                ]
            })
        reqs.append(json.loads(req.data.decode("utf-8")))
        return _FakeResponse({
            "candidates": [
                {
                    "finishReason": "MAX_TOKENS",
                    "content": {"parts": [{"text": '{"selected_option_ids": [0'}]},
                }
            ]
        })

    client = GeminiClient(GeminiConfig(api_key="MOCK", retry_sleep_s=0.0), transport=transport)
    lock_res = client.lock_best_working_model()
    assert lock_res.ok is True
    limits = client.get_model_limits("gemini-2.5-flash")
    assert limits.input_token_limit == 1048576
    assert limits.output_token_limit == 8192

    resp = client.call_ai("Hello", max_output_tokens=16384, thinking_budget=2048)
    assert resp.truncated is True
    assert resp.finish_reason == "MAX_TOKENS"
    # Clamped to discovered model outputTokenLimit (8192)
    assert reqs[0]["generationConfig"]["maxOutputTokens"] == 8192


def test_context_limit_exceeded_or_truncated_dom_enters_review_without_guessing():
    class _Tab:
        clicked = False

        def bring_to_front(self):
            return None

        def evaluate(self, script, arg=None):
            if "data-bot-opt-id" in script and "questionTextWithBlanks" in script:
                return {
                    "questionText": "Long text " * 500,
                    "options": [
                        {"id": 0, "text": "A", "rawText": "A", "inputType": "radio", "visible": True},
                        {"id": 1, "text": "B", "rawText": "B", "inputType": "radio", "visible": True},
                    ],
                    "blanks": [],
                    "truncated": False,
                }
            return None

        def locator(self, _s):
            self.clicked = True
            raise AssertionError("Must not click when context limit exceeded")

    client = GeminiClient(GeminiConfig(api_key="MOCK", retry_sleep_s=0.0))
    client.best_working_models = ["gemini-2.5-flash"]
    # Simulate a tiny model context window (500 tokens)
    from smartsolver.ai.gemini import ModelLimits
    client.model_limits["gemini-2.5-flash"] = ModelLimits(input_token_limit=500, output_token_limit=256)

    tab = _Tab()
    res = solve_mcq_or_fill_blank(tab, client, confirm_submit=True)
    assert res.ok is False
    assert res.needs_manual_review is True
    assert res.review_only_pending is True
    assert res.diagnostics.context_limit_reached is True
    assert "exceeds model context capacity" in res.error.lower()
    assert tab.clicked is False


def test_logs_view_expandable_diagnostics_panel(qapp):
    lv = LogsView(compact=True)
    assert lv._diag_panel.isHidden()
    lv.set_diagnostics({
        "raw_question_length": 9420,
        "prompt_question_length": 10200,
        "paragraph_count": 4,
        "code_block_count": 2,
        "table_count": 1,
        "option_count": 4,
        "extraction_complete": True,
        "truncated": False,
        "context_limit_reached": False,
        "gemini_model": "gemini-2.5-flash",
        "gemini_request_status": "ok:STOP",
        "validation_status": "ACCEPTED_EXACT",
    })
    lv._btn_diag.click()
    assert not lv._diag_panel.isHidden()
    txt = lv._diag_panel.toPlainText()
    assert "Original Length: 9420" in txt
    assert "Code Blocks: 2 | Tables: 1 | Options: 4" in txt
    assert "Extraction Complete: True | Truncated: False" in txt
    assert "ACCEPTED_EXACT" in txt


def test_long_question_dataset_20_cases_extraction_context_mapping_and_selection():
    dataset = build_long_question_dataset()
    assert len(dataset) >= 20

    # 1. Independently verify completeness of every long question context
    for q in dataset:
        canon = canonicalize_options(q.extracted_data.get("options", []))
        ctx = build_long_question_context(q.extracted_data, canon, q.extracted_data.get("blanks", []))
        assert ctx.completeness_ok is True, f"{q.question_id} failed completeness: {ctx.omitted_reason}"

    # 2. Verify pipeline evaluation (extraction -> prompt -> parse -> reconcile -> select -> verify)
    reqs = []

    def fake_factory(item):
        opts = item.extracted_data["options"]
        payload = {
            "question_type": item.category,
            "selected_option_ids": item.expected_ids,
            "selected_option_texts": [opts[i]["text"] for i in item.expected_ids],
            "fill_values": [],
            "reasoning_summary": "Verified complete context",
            "confidence": 0.99,
            "ambiguity_detected": False,
            "needs_manual_review": False,
        }

        def transport(req, timeout=0):
            reqs.append(json.loads(req.data.decode("utf-8")))
            return _FakeResponse({"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]})

        c = GeminiClient(GeminiConfig(api_key="MOCK", retry_sleep_s=0.0), transport=transport)
        c.best_working_models = ["gemini-2.5-flash"]
        return c

    metrics = evaluate_mcq_dataset(dataset, fake_factory)
    assert metrics.total_evaluated == 20
    assert metrics.correct_answers == 20
    assert metrics.incorrect_answers == 0
    assert metrics.extraction_failures == 0
    assert metrics.selection_mapping_failures == 0
    # Verify thinkingBudget=2048 & maxOutputTokens=2048 were requested for complex/long questions
    assert any(r["generationConfig"].get("maxOutputTokens") == 2048 for r in reqs)
    assert any(r["generationConfig"].get("thinkingConfig", {}).get("thinkingBudget") == 2048 for r in reqs)
