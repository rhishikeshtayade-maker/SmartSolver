"""Regression tests for option indexing, ID/text reconciliation, stale/hidden DOM guards, and AutoMCQ safety."""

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
    canonicalize_options,
    find_ids_by_text,
    verify_exact_selection,
)
from smartsolver.solvers.mcq import (
    reconcile_option_ids_and_texts,
    solve_mcq_or_fill_blank,
)
from smartsolver.state import CommandType, ExecutionStatus
from smartsolver.worker import BotWorkerThread


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _pump(app: QApplication, sec: float = 0.25) -> None:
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


class _ControlledTab:
    def __init__(
        self,
        data_seq: list[dict],
        input_type: str = "radio",
        fail_click: bool = False,
    ) -> None:
        self.url = "https://learning.ccbp.in/mcq-practice"
        self._data_seq = data_seq
        self._extract_calls = 0
        self.input_type = input_type
        self.fail_click = fail_click
        self.selected: set[int] = set()
        self.submitted = 0
        self.clicked_ids: list[int] = []

    def bring_to_front(self) -> None:
        return None

    def goto(self, url: str, wait_until: str = "domcontentloaded") -> None:
        self.url = url

    def screenshot(self, type: str = "jpeg", quality: int = 60) -> bytes:
        return b"JPEG"

    def evaluate(self, script: str, arg=None):
        if "visibilityState" in script:
            return True
        if "ProfileContainer" in script and "pipeMatch" in script:
            return "Rhishikesh | ID: N26MH01A033"
        if "hasLoginInput" in script and "hasMcqOptions" in script:
            return {"hasProfile": True, "hasPracticeAction": True, "hasPortalControls": True}
        if "isExplicitMcqHeader" in script and "hasWritableEditor" in script:
            return "MCQ_PRACTICE"
        if "completionPhrases" in script:
            return False
        if "data-bot-opt-id" in script and "questionTextWithBlanks" in script:
            idx = min(self._extract_calls, len(self._data_seq) - 1)
            self._extract_calls += 1
            return self._data_seq[idx]
        if "aria-checked" in script:
            for oid in range(10):
                if f'[data-bot-opt-id="{oid}"]' in script:
                    return oid in self.selected
            return False
        if "submitPresent" in script and "hasNext" in script:
            return {"supported": True, "submitPresent": True, "submitEnabled": True, "submitLabel": "submit", "hasNext": False, "nextLabel": ""}
        if "excludedWords" in script and arg == "submit":
            self.submitted += 1
            return "submit"
        return None

    def locator(self, selector: str):
        tab = self

        class _Loc:
            @property
            def first(self):
                return self

            def count(self) -> int:
                return 1

            def scroll_into_view_if_needed(self, timeout: int = 1200) -> None:
                return None

            def locator(self, _sub: str):
                return self

            def click(self, timeout: int = 800) -> None:
                for oid in range(10):
                    if f'"{oid}"' in selector:
                        tab.clicked_ids.append(oid)
                        if not tab.fail_click:
                            if tab.input_type == "radio":
                                tab.selected.clear()
                            if oid in tab.selected and tab.input_type == "checkbox":
                                tab.selected.remove(oid)
                            else:
                                tab.selected.add(oid)
                        return

        return _Loc()


def _q(options: list[dict], question_text: str = "What is the output?", is_multi: bool = False) -> dict:
    return {
        "questionText": question_text,
        "codeText": "",
        "tablesText": "",
        "options": options,
        "blanks": [],
        "isMultiSelectHint": is_multi,
    }


def test_1_valid_id_and_matching_text():
    opts = canonicalize_options([
        {"id": 0, "text": "Alpha", "rawText": "Alpha", "inputType": "radio"},
        {"id": 1, "text": "Beta", "rawText": "Beta", "inputType": "radio"},
    ])
    ok, ids, status, err = reconcile_option_ids_and_texts([1], ["Beta"], opts, "Beta is right", is_multi=False)
    assert ok is True and ids == [1] and status == "ACCEPTED_EXACT" and err == ""


def test_2_reproduce_ids_1_vs_texts_0_contradiction_rejected_to_review():
    """Exact reproduction of: Option ID/text mismatch: ids=[1] vs texts=[0]; manual review required."""
    tab = _ControlledTab([
        _q([
            {"id": 0, "text": "10", "rawText": "10", "inputType": "radio"},
            {"id": 1, "text": "100", "rawText": "100", "inputType": "radio"},
        ])
    ])
    logs = []
    client = _mock_gemini({
        "question_type": "single_choice",
        "selected_option_ids": [1],
        "selected_option_texts": ["10"],  # Contradicts ID 1 ("100")!
        "reasoning_summary": "100 is printed",  # Reasoning cites 100, NOT 10 -> genuine contradiction!
        "confidence": 0.9,
        "ambiguity_detected": False,
        "needs_manual_review": False,
    })
    res = solve_mcq_or_fill_blank(tab, client, confirm_submit=True, log=lambda l, m: logs.append((l, m)))
    assert res.ok is False
    assert res.needs_manual_review is True
    assert res.review_only_pending is True
    assert "ids=[1] vs texts=[0]" in res.error
    assert tab.clicked_ids == []
    assert tab.submitted == 0
    assert any("REJECTED_CONTRADICTION" in m for _, m in logs)


def test_3_zero_based_vs_one_based_reconciled_only_when_reasoning_confirms():
    opts = canonicalize_options([
        {"id": 0, "text": "tuple", "rawText": "tuple", "inputType": "radio"},
        {"id": 1, "text": "list", "rawText": "list", "inputType": "radio"},
    ])
    ok, ids, status, _ = reconcile_option_ids_and_texts(
        [1],
        ["tuple"],
        opts,
        reasoning_summary="tuple is immutable whereas list is mutable",
        is_multi=False,
    )
    # Wait: both "tuple" and "list" appear in reasoning above, so it refuses to guess!
    assert ok is False

    ok2, ids2, status2, _ = reconcile_option_ids_and_texts(
        [1],
        ["tuple"],
        opts,
        reasoning_summary="tuple is immutable",
        is_multi=False,
    )
    assert ok2 is True and ids2 == [0] and status2 == "RECONCILED_ONE_BASED"


def test_4_duplicate_option_text_handled_safely():
    raw_opts = [
        {"id": 0, "text": "Error", "rawText": "Error", "inputType": "radio"},
        {"id": 1, "text": "Error", "rawText": "Error", "inputType": "radio"},
    ]
    # Text-only lookup cannot disambiguate duplicates
    assert find_ids_by_text(["Error"], raw_opts) == []
    # Valid ID + matching text at that ID succeeds
    opts = canonicalize_options(raw_opts)
    ok, ids, status, _ = reconcile_option_ids_and_texts([1], ["Error"], opts, is_multi=False)
    assert ok is True and ids == [1] and status == "ACCEPTED_EXACT"


def test_5_similar_numeric_options_10_vs_100():
    raw_opts = [
        {"id": 0, "text": "10", "rawText": "10"},
        {"id": 1, "text": "100", "rawText": "100"},
    ]
    assert find_ids_by_text(["100"], raw_opts) == [1]
    assert find_ids_by_text(["10"], raw_opts) == [0]


def test_6_code_output_options_3_4_and_4_4_and_1_2_3():
    tab = _ControlledTab([
        _q([
            {"id": 0, "text": "3 4", "rawText": "3 4", "inputType": "radio"},
            {"id": 1, "text": "4 4", "rawText": "4 4", "inputType": "radio"},
            {"id": 2, "text": "1 2 3", "rawText": "1 2 3", "inputType": "radio"},
        ])
    ])
    client = _mock_gemini({
        "question_type": "code_output",
        "selected_option_ids": [1],
        "selected_option_texts": ["4 4"],
        "reasoning_summary": "4 4 is output",
        "confidence": 0.99,
    })
    res = solve_mcq_or_fill_blank(tab, client, confirm_submit=False)
    assert res.ok is True and res.selected_ids == [1] and tab.selected == {1}


def test_7_single_select_radio_rejects_multiple_ids():
    ok, _, err = validate_mcq_response_payload({"selected_option_ids": [0, 1]}, num_options=3, is_multi=False)
    assert ok is False and "multiple" in err.lower()


def test_8_multi_select_checkbox_supports_single_and_multiple_answers():
    tab_one = _ControlledTab(
        [_q([
            {"id": 0, "text": "tuple", "rawText": "tuple", "inputType": "checkbox"},
            {"id": 1, "text": "list", "rawText": "list", "inputType": "checkbox"},
        ], is_multi=True)],
        input_type="checkbox",
    )
    res1 = solve_mcq_or_fill_blank(tab_one, _mock_gemini({
        "question_type": "multiple_choice",
        "selected_option_ids": [0],
        "selected_option_texts": ["tuple"],
        "reasoning_summary": "Only tuple is immutable",
    }))
    assert res1.ok is True and res1.selected_ids == [0] and tab_one.selected == {0}

    tab_two = _ControlledTab(
        [_q([
            {"id": 0, "text": "tuple", "rawText": "tuple", "inputType": "checkbox"},
            {"id": 1, "text": "list", "rawText": "list", "inputType": "checkbox"},
            {"id": 2, "text": "str", "rawText": "str", "inputType": "checkbox"},
        ], is_multi=True)],
        input_type="checkbox",
    )
    res2 = solve_mcq_or_fill_blank(tab_two, _mock_gemini({
        "question_type": "multiple_choice",
        "selected_option_ids": [0, 2],
        "selected_option_texts": ["tuple", "str"],
        "reasoning_summary": "tuple and str are immutable",
    }))
    assert res2.ok is True and res2.selected_ids == [0, 2] and tab_two.selected == {0, 2}


def test_9_hidden_duplicate_dom_options_filtered():
    assert "isVisibleOption" in _EXTRACT_MCQ_JS
    opts = canonicalize_options([
        {"id": 0, "text": "HiddenDup", "rawText": "HiddenDup", "visible": False},
        {"id": 1, "text": "VisibleA", "rawText": "VisibleA", "visible": True},
    ])
    assert len(opts) == 1 and opts[0].exact_text == "VisibleA"


def test_10_stale_option_ids_from_previous_question_aborted():
    q1 = _q([{"id": 0, "text": "OldA", "rawText": "OldA"}, {"id": 1, "text": "OldB", "rawText": "OldB"}], question_text="Q1?")
    q2 = _q([{"id": 0, "text": "NewA", "rawText": "NewA"}, {"id": 1, "text": "NewB", "rawText": "NewB"}], question_text="Q2?")
    tab = _ControlledTab([q1, q2])  # First extract returns q1; post-AI check returns q2!
    client = _mock_gemini({
        "question_type": "single_choice",
        "selected_option_ids": [0],
        "selected_option_texts": ["OldA"],
        "reasoning_summary": "OldA",
    })
    res = solve_mcq_or_fill_blank(tab, client, confirm_submit=True)
    assert res.ok is False and "changed on page" in res.error.lower()
    assert tab.clicked_ids == [] and tab.submitted == 0


def test_11_invalid_ids_outside_option_range_rejected():
    ok, _, err = validate_mcq_response_payload({"selected_option_ids": [5]}, num_options=4)
    assert ok is False and "out of range" in err.lower()


def test_12_ambiguous_answer_mapping_rejected():
    tab = _ControlledTab([
        _q([{"id": 0, "text": "A", "rawText": "A"}, {"id": 1, "text": "B", "rawText": "B"}])
    ])
    res = solve_mcq_or_fill_blank(tab, _mock_gemini({
        "selected_option_ids": [0],
        "selected_option_texts": ["A"],
        "ambiguity_detected": True,
        "reasoning_summary": "Ambiguous",
    }))
    assert res.ok is False and res.needs_manual_review is True and tab.clicked_ids == []


def test_13_and_14_exact_dom_selection_and_failed_dom_selection():
    tab_ok = _ControlledTab([
        _q([{"id": 0, "text": "A", "rawText": "A"}, {"id": 1, "text": "B", "rawText": "B"}])
    ])
    res_ok = solve_mcq_or_fill_blank(tab_ok, _mock_gemini({
        "selected_option_ids": [1],
        "selected_option_texts": ["B"],
        "reasoning_summary": "B",
    }))
    assert res_ok.ok is True
    assert verify_exact_selection(tab_ok, [1], 2) == (True, "")

    tab_fail = _ControlledTab(
        [_q([{"id": 0, "text": "A", "rawText": "A"}, {"id": 1, "text": "B", "rawText": "B"}])],
        fail_click=True,
    )
    res_fail = solve_mcq_or_fill_blank(tab_fail, _mock_gemini({
        "selected_option_ids": [1],
        "selected_option_texts": ["B"],
        "reasoning_summary": "B",
    }))
    assert res_fail.ok is False and res_fail.needs_manual_review is True


def test_15_no_submission_after_validation_failure_in_auto_mcq(qapp, tmp_path):
    tab = _ControlledTab([
        _q([
            {"id": 0, "text": "10", "rawText": "10", "inputType": "radio"},
            {"id": 1, "text": "100", "rawText": "100", "inputType": "radio"},
        ])
    ])
    pm = type("PM", (), {
        "chromium": None,
        "__enter__": lambda s: s,
        "__exit__": lambda s, *a: None,
        "launch_persistent_context": lambda s, **kw: type("Ctx", (), {"pages": [tab], "close": lambda c: None})(),
    })()
    pm.chromium = pm

    worker = BotWorkerThread(
        poll_interval_s=0.01,
        use_mock_browser=False,
        gemini_client=_mock_gemini({
            "selected_option_ids": [1],
            "selected_option_texts": ["10"],
            "reasoning_summary": "100",
        }),
        playwright_factory=lambda: pm,
        config_file=tmp_path / "cfg.json",
    )
    worker.start()
    worker.enqueue(CommandType.LAUNCH_BROWSER)
    worker.enqueue(CommandType.START_AUTO_MCQ)
    _pump(qapp, 0.35)

    assert tab.submitted == 0
    assert worker.current_state.solved_count == 0
    assert worker.current_state.auto_mcq_running is False
    assert worker.current_state.execution_status == ExecutionStatus.ERROR
    assert "ids=[1] vs texts=[0]" in worker.current_state.mcq_error_reason

    worker.request_shutdown()
    assert worker.wait(2000)
