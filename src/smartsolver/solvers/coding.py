"""Coding question solver reconstructed from `bot.pyc` (`L1403-1516`).

Enforces explicit user confirmation before submitting (`confirm_submit=False` default).
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from enum import Enum
import json
import re
import time
from typing import Any, Callable

from smartsolver.ai.gemini import GeminiClient
from smartsolver.ai.parsers import parse_ai_coding_response
from smartsolver.browser.coding_nav import (
    CodingExecutionState,
    extract_current_coding_question_meta,
    submit_coding_and_verify,
    verify_coding_testcases_detailed,
)
from smartsolver.browser.editor_dom import (
    click_editor_language_tab,
    click_run_and_read_testcases,
    extract_coding_context,
    get_active_editor_code,
    inject_code_into_editor,
)
from smartsolver.browser.portal import detect_page_type
from smartsolver.state import PageType


class CodingQuestionType(str, Enum):
    STANDARD_IO = "STANDARD_IO"
    CLASS_BASED_INTERNAL = "CLASS_BASED_INTERNAL"


def extract_protected_default_test(starter_code: str) -> str:
    """Extract verbatim `def default_test(...): ...` block (and optional invocation) if present in starter code."""
    if not starter_code or "def default_test" not in starter_code:
        return ""
    lines = starter_code.replace("\r\n", "\n").split("\n")
    start_idx = -1
    for i, ln in enumerate(lines):
        if re.match(r"^\s*(?:#.*(?:do not|don't|must not)\s+(?:edit|modify|delete).*|def\s+default_test\s*\()", ln, re.IGNORECASE):
            if "def default_test" in ln or (
                i + 1 < len(lines) and re.search(r"def\s+default_test\s*\(", "\n".join(lines[i : i + 3]))
            ):
                start_idx = i
                break
    if start_idx < 0:
        for i, ln in enumerate(lines):
            if re.match(r"^\s*def\s+default_test\s*\(", ln):
                start_idx = i
                break
    if start_idx < 0:
        return ""
    return "\n".join(lines[start_idx:]).rstrip()


def preserve_protected_default_test(generated_code: str, starter_code: str) -> str:
    """Guarantee protected `def default_test` from starter code is preserved verbatim without modification/deletion."""
    protected = extract_protected_default_test(starter_code)
    if not protected:
        return generated_code
    if protected in generated_code:
        return generated_code
    # Remove any AI-altered `def default_test` (plus trailing comment/call) and append exact original block
    gen_lines = generated_code.replace("\r\n", "\n").split("\n")
    cut_idx = len(gen_lines)
    for i, ln in enumerate(gen_lines):
        if re.match(r"^\s*def\s+default_test\s*\(", ln):
            cut_idx = i
            # Also trim an immediately preceding "# Do not edit/delete" comment if AI emitted one
            if i > 0 and re.search(r"default_test|do not edit|don't modify", gen_lines[i - 1], re.IGNORECASE):
                cut_idx = i - 1
            break
    kept_body = "\n".join(gen_lines[:cut_idx]).rstrip()
    return f"{kept_body}\n\n\n{protected}\n" if kept_body else f"{protected}\n"


def detect_coding_question_type(description: str, existing_codes: dict[str, str]) -> CodingQuestionType:
    """Classify coding problem as standard I/O or class-based / internal `default_test` task."""
    desc_low = (description or "").lower()
    joined_starter = "\n".join(existing_codes.values()).lower()
    if (
        "default_test" in joined_starter
        or "default_test" in desc_low
        or "tested internally" in desc_low
        or "internal test" in desc_low
        or (("do not edit or delete" in desc_low or "must not be edited" in desc_low or "do not modify" in desc_low) and "class " in desc_low)
    ):
        return CodingQuestionType.CLASS_BASED_INTERNAL
    return CodingQuestionType.STANDARD_IO


@dataclass
class CodingSolveResult:
    ok: bool
    all_passed: bool = False
    passed: int = 0
    failed: int = 0
    total: int = 0
    attempts_used: int = 0
    summary: str = ""
    editor_result: str = ""
    generated_code: dict[str, str] = field(default_factory=dict)
    submitted: bool = False
    pending_confirmation: bool = False
    cancelled: bool = False
    invalid_key: bool = False
    error: str = ""
    question_title: str = ""
    question_identifier: str = ""
    question_type: str = CodingQuestionType.STANDARD_IO.value
    case1_status: str = ""
    case2_status: str = ""
    internal_test_status: str = ""
    ambiguous_result: bool = False
    submission_status: str = ""
    submission_verified: bool = False
    session_expired: bool = False


def solve_coding_question(
    tab: Any | None,
    gemini: GeminiClient,
    live_typing_mode: bool = False,
    confirm_submit: bool = False,
    max_attempts: int = 3,
    should_stop: Callable[[], bool] | None = None,
    log: Callable[[str, str], None] | None = None,
    state_cb: Callable[[CodingExecutionState, str], None] | None = None,
) -> CodingSolveResult:
    """Reconstructed `bot.py:1403` — solves coding questions with testcase retry loop.

    Does NOT automatically click Submit unless `confirm_submit=True` and `all_passed=True`.
    """
    def _emit_exec(st: CodingExecutionState, reason: str = "") -> None:
        if state_cb:
            state_cb(st, reason)

    if tab is None:
        return CodingSolveResult(ok=False, error="No active browser tab.")

    if detect_page_type(tab) == PageType.LOGIN:
        return CodingSolveResult(
            ok=False,
            session_expired=True,
            error="Portal session expired; please log in.",
        )

    _emit_exec(CodingExecutionState.DETECTING_QUESTION, "Extracting question metadata")
    meta = extract_current_coding_question_meta(tab)
    q_title = str(meta.get("title") or "").strip()
    q_ident = str(meta.get("identifier") or "").strip()

    try:
        ctx = extract_coding_context(tab)
    except Exception as exc:
        return CodingSolveResult(
            ok=False,
            question_title=q_title,
            question_identifier=q_ident,
            error=f"Coding context extraction failed: {exc}",
        )

    if not isinstance(ctx, dict):
        return CodingSolveResult(
            ok=False,
            question_title=q_title,
            question_identifier=q_ident,
            error="Unexpected coding page layout: failed to extract context.",
        )

    description = str(ctx.get("description") or "").strip()
    if not description:
        return CodingSolveResult(
            ok=False,
            question_title=q_title,
            question_identifier=q_ident,
            error="Problem statement is empty or layout unrecognized.",
        )

    _emit_exec(CodingExecutionState.ANALYSING, f"Analysing '{q_title or 'Coding Practice'}'")
    editor_tabs = ctx.get("editorTabs") or []
    is_web = any(t in ("HTML", "CSS", "JAVASCRIPT", "JS") for t in editor_tabs)

    existing_codes: dict[str, str] = {}
    if is_web:
        for t_name in editor_tabs:
            if click_editor_language_tab(tab, t_name):
                existing_codes[t_name] = get_active_editor_code(tab)
    else:
        existing_codes["MAIN"] = get_active_editor_code(tab)

    q_kind = detect_coding_question_type(description, existing_codes)
    starter_main = existing_codes.get("MAIN", "")
    has_protected_default_test = bool(extract_protected_default_test(starter_main))

    if log:
        tab_desc = ", ".join(editor_tabs) if editor_tabs else "SINGLE EDITOR"
        log("INFO", f"Question detected: {q_title or 'Coding Practice'} | Type: {q_kind.value} | Tabs: {tab_desc}")
        log("INFO", f"Problem statement extracted ({len(description)} chars; protected default_test={has_protected_default_test}).")

    ss_b64: str | None = None
    try:
        ss_bytes = tab.screenshot(type="jpeg", quality=60)
        ss_b64 = base64.b64encode(ss_bytes).decode("utf-8")
    except Exception:
        ss_b64 = None

    failed_feedback = ""
    last_sol: dict[str, str] = {}
    passed = 0
    failed = 0
    total = 0
    summary = ""
    c1_status = ""
    c2_status = ""
    internal_status = ""

    type_rules = (
        "CLASS-BASED / INTERNAL TEST QUESTION RULES:\n"
        "- Implement all requested classes, attributes, and methods faithfully.\n"
        "- The portal tests this question internally (e.g. using `default_test`). Do NOT invent stdin input()/print() I/O unless explicitly required.\n"
        "- CRITICAL: You MUST preserve `def default_test` and any existing protected test helper code verbatim without modifying or deleting it.\n"
        if q_kind == CodingQuestionType.CLASS_BASED_INTERNAL
        else "STANDARD INPUT/OUTPUT QUESTION RULES:\n"
        "- Read problem statement, constraints, examples, and any required function signatures carefully.\n"
        "- Preserve required function/class names and match exact input/output formatting.\n"
    )

    for attempt in range(1, max_attempts + 1):
        if should_stop and should_stop():
            return CodingSolveResult(
                ok=False,
                attempts_used=attempt - 1,
                question_title=q_title,
                question_identifier=q_ident,
                question_type=q_kind.value,
                cancelled=True,
                error="Stopped by user.",
            )

        _emit_exec(CodingExecutionState.GENERATING_CODE, f"Attempt {attempt}/{max_attempts}")
        if log:
            log("INFO", f"Generating code with {gemini.active_model} (Attempt {attempt}/{max_attempts})...")

        prompt = (
            "You are an expert NxtWave CCBP coding solver.\n"
            "Read the problem description, starter code, image URLs, and any failed testcase logs carefully.\n"
            f"QUESTION TYPE: {q_kind.value}\n"
            f"{type_rules}\n"
            f"PROBLEM DESCRIPTION:\n{description}\n"
            f"\nIMAGE URLS IN QUESTION:\n{json.dumps(ctx.get('images', [])[:2])}\n"
            f"\nAVAILABLE EDITOR TABS: {editor_tabs or 'SINGLE_EDITOR'}\n"
            f"\nEXISTING / STARTER CODE IN EDITOR:\n{json.dumps(existing_codes)}\n"
            f"{failed_feedback}\n"
            "CRITICAL RULES:\n"
            "1. Preserve all required IDs, class names, exact text capitalization, hex colors, font families, and URLs mentioned in the description.\n"
            "2. NEVER cut off or omit the top lines of HTML/CSS/Python/SQL code or delete `default_test`. Output the COMPLETE file content for each required tab.\n"
            "3. If a testcase requires an `!important` declaration or specific HTML tag (`<h1>`, `<p>`, `<button>`, `<img>`, etc.), include it.\n"
            "4. Output your code inside these exact XML tags (do NOT use JSON):\n"
            "<HTML_CODE>\n(full HTML code here if HTML tab exists, else leave empty)\n</HTML_CODE>\n"
            "<CSS_CODE>\n(full CSS code here if CSS tab exists, else leave empty)\n</CSS_CODE>\n"
            "<JS_CODE>\n(full JavaScript code here if JAVASCRIPT/JS tab exists, else leave empty)\n</JS_CODE>\n"
            "<SINGLE_CODE>\n(full Python / SQL / Java / C code here if single editor mode, else leave empty)\n</SINGLE_CODE>"
        )

        resp = gemini.call_ai(prompt, images_b64=ss_b64, max_timeout=25.0, thinking_budget=256)
        if should_stop and should_stop():
            return CodingSolveResult(
                ok=False,
                attempts_used=attempt,
                question_title=q_title,
                question_identifier=q_ident,
                question_type=q_kind.value,
                cancelled=True,
                error="Stopped during AI code generation; editor not modified.",
            )
        if resp.invalid_key:
            return CodingSolveResult(
                ok=False,
                attempts_used=attempt,
                question_title=q_title,
                question_identifier=q_ident,
                question_type=q_kind.value,
                invalid_key=True,
                error=resp.error,
            )
        if not resp.text:
            return CodingSolveResult(
                ok=False,
                attempts_used=attempt,
                question_title=q_title,
                question_identifier=q_ident,
                question_type=q_kind.value,
                error=resp.error or "AI did not return a response.",
            )

        sol = parse_ai_coding_response(resp.text)
        if not sol:
            return CodingSolveResult(
                ok=False,
                attempts_used=attempt,
                question_title=q_title,
                question_identifier=q_ident,
                question_type=q_kind.value,
                error="Could not extract code blocks from AI response.",
            )
        last_sol = sol
        if log:
            log("INFO", f"Code generated (Attempt {attempt}/{max_attempts}).")

        _emit_exec(CodingExecutionState.INSERTING_CODE, f"Attempt {attempt}/{max_attempts}")
        last_injected = ""
        inserted_ok = True
        if is_web:
            if sol.get("html") and "HTML" in editor_tabs:
                click_editor_language_tab(tab, "HTML")
                inserted_ok = inserted_ok and inject_code_into_editor(
                    tab, sol["html"], live_typing_mode=live_typing_mode, should_stop=should_stop
                )
                last_injected = sol["html"]
            if sol.get("css") and "CSS" in editor_tabs:
                click_editor_language_tab(tab, "CSS")
                inserted_ok = inserted_ok and inject_code_into_editor(
                    tab, sol["css"], live_typing_mode=live_typing_mode, should_stop=should_stop
                )
                last_injected = sol["css"]
            js_tab = "JAVASCRIPT" if "JAVASCRIPT" in editor_tabs else ("JS" if "JS" in editor_tabs else "")
            if sol.get("javascript") and js_tab:
                click_editor_language_tab(tab, js_tab)
                inserted_ok = inserted_ok and inject_code_into_editor(
                    tab, sol["javascript"], live_typing_mode=live_typing_mode, should_stop=should_stop
                )
                last_injected = sol["javascript"]
        else:
            code_to_put = sol.get("single_code") or sol.get("html") or sol.get("javascript") or sol.get("css") or ""
            if not code_to_put:
                return CodingSolveResult(
                    ok=False,
                    attempts_used=attempt,
                    question_title=q_title,
                    question_identifier=q_ident,
                    question_type=q_kind.value,
                    error="AI returned empty code.",
                )
            if q_kind == CodingQuestionType.CLASS_BASED_INTERNAL and has_protected_default_test:
                preserved = preserve_protected_default_test(code_to_put, starter_main)
                if preserved != code_to_put and log:
                    log("WARNING", "Restored protected `default_test` block from starter code before insertion.")
                code_to_put = preserved
                last_sol["single_code"] = code_to_put
            inserted_ok = inject_code_into_editor(
                tab, code_to_put, live_typing_mode=live_typing_mode, should_stop=should_stop
            )
            last_injected = code_to_put

        if should_stop and should_stop():
            return CodingSolveResult(
                ok=False,
                attempts_used=attempt,
                question_title=q_title,
                question_identifier=q_ident,
                question_type=q_kind.value,
                generated_code=last_sol,
                editor_result="Injected" if inserted_ok else "Failed",
                cancelled=True,
                error="Stopped before running testcases.",
            )

        if not inserted_ok:
            _emit_exec(CodingExecutionState.TESTS_FAILED, "Editor insertion failed")
            failed_feedback = "\nPrevious editor insertion failed; ensure complete valid code.\n"
            if attempt < max_attempts:
                continue
            return CodingSolveResult(
                ok=False,
                attempts_used=attempt,
                question_title=q_title,
                question_identifier=q_ident,
                question_type=q_kind.value,
                generated_code=last_sol,
                editor_result="Insert Failed",
                error="Editor insertion failed; refused to run stale editor code.",
            )

        _emit_exec(CodingExecutionState.READY_TO_RUN, "Code inserted; clicking Run")
        _emit_exec(CodingExecutionState.RUNNING, f"Running tests (Attempt {attempt}/{max_attempts})")
        if log:
            log("INFO", "Code inserted into editor cleanly.")
            log("INFO", "Run initiated; waiting for Case 1 / Case 2 / internal test results...")

        tc_result = click_run_and_read_testcases(
            tab,
            current_code_to_retry=last_injected,
            should_stop=should_stop,
            log=(lambda m: log("INFO", m)) if log else None,
        )

        if should_stop and should_stop():
            return CodingSolveResult(
                ok=False,
                attempts_used=attempt,
                question_title=q_title,
                question_identifier=q_ident,
                question_type=q_kind.value,
                generated_code=last_sol,
                editor_result="Injected",
                cancelled=True,
                error="Stopped while testcases were running; submission blocked.",
            )

        _emit_exec(CodingExecutionState.VERIFYING_TESTS, "Verifying execution output")
        passed = int(tc_result.get("passed", 0) or 0)
        failed = int(tc_result.get("failed", 0) or 0)
        total = int(tc_result.get("total", 0) or 0)
        summary = str(tc_result.get("summary", ""))
        internal_status = str(tc_result.get("internal_test_status") or "").strip()
        cases_ok, c1_status, c2_status, case_err = verify_coding_testcases_detailed(
            tc_result, question_type=q_kind.value
        )

        if log:
            log("INFO", f"Case 1 result: {c1_status} | Case 2 result: {c2_status} | Internal: {internal_status or 'N/A'} (Passed {passed}/{total}, Failed {failed})")

        # Reject ambiguous results (stale indicators or 'Compiled Successfully' only) cleanly instead of guessing!
        if tc_result.get("stale_result") or tc_result.get("compiled_only"):
            _emit_exec(CodingExecutionState.PAUSED, case_err)
            return CodingSolveResult(
                ok=False,
                all_passed=False,
                passed=passed,
                failed=failed,
                total=total,
                attempts_used=attempt,
                summary=summary,
                editor_result="Injected",
                generated_code=last_sol,
                question_title=q_title,
                question_identifier=q_ident,
                question_type=q_kind.value,
                case1_status=c1_status,
                case2_status=c2_status,
                internal_test_status=internal_status,
                ambiguous_result=True,
                submission_status="Paused (Ambiguous Test Output)",
                error=case_err,
            )

        if cases_ok:
            _emit_exec(CodingExecutionState.TESTS_PASSED, "All required tests passed")
            if log:
                log("SUCCESS", f"Tests passed ({passed}/{total}) – transitioning cleanly toward submission.")
            if should_stop and should_stop():
                return CodingSolveResult(
                    ok=False,
                    attempts_used=attempt,
                    question_title=q_title,
                    question_identifier=q_ident,
                    question_type=q_kind.value,
                    generated_code=last_sol,
                    editor_result="Injected",
                    case1_status=c1_status,
                    case2_status=c2_status,
                    internal_test_status=internal_status,
                    summary=summary,
                    cancelled=True,
                    error="Stopped before submission.",
                )
            submitted = False
            sub_status = "Awaiting Confirm & Submit"
            sub_verified = False
            if confirm_submit:
                _emit_exec(CodingExecutionState.READY_TO_SUBMIT, "Ready to submit")
                _emit_exec(CodingExecutionState.SUBMITTING, "Clicking Submit")
                if log:
                    log("INFO", "Submission initiated...")
                sub_ok, sub_detail, sub_err = submit_coding_and_verify(
                    tab,
                    should_stop=should_stop,
                    expected_identifiers=[k for k in (meta.get("raw_id", ""), q_ident, meta.get("canonical_url", "")) if k],
                )
                if should_stop and should_stop():
                    return CodingSolveResult(
                        ok=False,
                        attempts_used=attempt,
                        question_title=q_title,
                        question_identifier=q_ident,
                        question_type=q_kind.value,
                        generated_code=last_sol,
                        editor_result="Injected",
                        case1_status=c1_status,
                        case2_status=c2_status,
                        internal_test_status=internal_status,
                        summary=summary,
                        cancelled=True,
                        error=sub_err or "Stopped during submission.",
                    )
                if not sub_ok:
                    _emit_exec(CodingExecutionState.ERROR, sub_err or "Submission failed")
                    if log:
                        log("ERROR", f"Submission rejected or unverified: {sub_err}")
                    return CodingSolveResult(
                        ok=False,
                        all_passed=True,
                        passed=passed,
                        failed=failed,
                        total=total,
                        attempts_used=attempt,
                        summary=summary,
                        editor_result="Injected",
                        generated_code=last_sol,
                        submitted=False,
                        question_title=q_title,
                        question_identifier=q_ident,
                        question_type=q_kind.value,
                        case1_status=c1_status,
                        case2_status=c2_status,
                        internal_test_status=internal_status,
                        submission_status=sub_detail or "Rejected",
                        submission_verified=False,
                        error=sub_err or "Coding submission rejected by portal.",
                    )
                submitted = True
                sub_verified = True
                sub_status = sub_detail or "Accepted"
                _emit_exec(CodingExecutionState.SUBMISSION_CONFIRMED, sub_status)
                if log:
                    log("SUCCESS", f"Submission accepted: {sub_status}")

            return CodingSolveResult(
                ok=True,
                all_passed=True,
                passed=passed,
                failed=failed,
                total=total,
                attempts_used=attempt,
                summary=summary,
                editor_result="Injected",
                generated_code=last_sol,
                submitted=submitted,
                pending_confirmation=not submitted,
                question_title=q_title,
                question_identifier=q_ident,
                question_type=q_kind.value,
                case1_status=c1_status,
                case2_status=c2_status,
                internal_test_status=internal_status,
                submission_status=sub_status,
                submission_verified=sub_verified,
            )

        _emit_exec(CodingExecutionState.TESTS_FAILED, case_err)
        if log:
            log("WARNING", f"Testcases failed (Attempt {attempt}/{max_attempts}): {case_err}")
        failed_feedback = (
            f"\nPREVIOUS ATTEMPT FAILED SOME TESTCASES!\n"
            f"TESTCASE PANEL OUTPUT:\n{summary or case_err}\n"
            "Fix the exact failed testcase requirements shown above while keeping all passing testcases intact!"
        )

    return CodingSolveResult(
        ok=False,
        all_passed=False,
        passed=passed,
        failed=failed,
        total=total,
        attempts_used=max_attempts,
        summary=summary,
        editor_result="Injected",
        generated_code=last_sol,
        question_title=q_title,
        question_identifier=q_ident,
        question_type=q_kind.value,
        case1_status=c1_status,
        case2_status=c2_status,
        internal_test_status=internal_status,
        submission_status="Not Submitted (Testcases Failed)",
        error="Reached max attempts without passing all testcases.",
    )
