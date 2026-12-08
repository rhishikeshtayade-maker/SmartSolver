"""MCQ and fill-in-the-blank solver reconstructed from `bot.pyc` (`L860-1013`).

Enforces explicit user confirmation before submitting (`confirm_submit=False` default).
"""

from __future__ import annotations

import base64
from dataclasses import asdict, dataclass, field
import re
import time
from typing import Any, Callable

from smartsolver.ai.gemini import GeminiClient
from smartsolver.ai.parsers import parse_ai_json, validate_typed_response_payload
from smartsolver.solvers.classifier import (
    CODE_OUTPUT_TYPES,
    QuestionClassification,
    QuestionType,
    classify_question,
    extract_code_evidence,
)
from smartsolver.browser.mcq_dom import (
    CanonicalOption,
    canonicalize_options,
    clear_unintended_selections,
    click_option_by_id,
    click_submit_or_next,
    compute_question_fingerprint,
    extract_mcq_and_blanks,
    extract_question_number,
    fill_input_blanks,
    find_exact_id_candidates,
    math_comparison_variants,
    normalize_for_match,
    normalize_math_expression,
    verify_exact_selection,
)


@dataclass
class McqCompletenessDiagnostics:
    """Question completeness and Gemini context diagnostics (never contains secrets)."""

    raw_question_length: int = 0
    prompt_question_length: int = 0
    paragraph_count: int = 0
    code_block_count: int = 0
    table_count: int = 0
    option_count: int = 0
    extraction_complete: bool = False
    truncated: bool = False
    context_limit_reached: bool = False
    estimated_prompt_tokens: int = 0
    model_input_token_limit: int | None = None
    gemini_model: str = ""
    gemini_request_status: str = "not_sent"
    validation_status: str = "pending"
    question_type_classified: str = ""
    failure_stage: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class LongQuestionContext:
    """Ordered, complete structured representation of a short or long CCBP MCQ."""

    headings_and_instructions: list[str]
    paragraphs: list[str]
    code_blocks: list[str]
    tables: list[str]
    conditions_and_constraints: list[str]
    formatted_context: str
    completeness_ok: bool
    omitted_reason: str = ""


_CONSTRAINT_RE = re.compile(
    r"\b(not|except|incorrect|false|must|only if|unless|never|always|assume|constraint|note|all of the following)\b",
    re.IGNORECASE,
)


def build_long_question_context(
    data: dict[str, Any],
    canonical_options: list[CanonicalOption],
    blanks: list[dict[str, Any]],
) -> LongQuestionContext:
    """Assemble ordered, non-truncated question sections and verify completeness."""
    raw_q = str(data.get("questionText") or "").strip()
    headings = [str(h).strip() for h in (data.get("headings") or []) if str(h).strip()]
    paragraphs = [str(p).strip() for p in (data.get("paragraphs") or []) if str(p).strip()]
    if not paragraphs and raw_q:
        paragraphs = [line.strip() for line in re.split(r"\n{2,}", raw_q) if line.strip()]

    code_blocks, _ = extract_code_evidence(data)
    code_blocks = [cb.strip("\r\n") for cb in code_blocks if cb.strip()]

    tables = [str(t).strip() for t in (data.get("tables") or []) if str(t).strip()]
    raw_tables = str(data.get("tablesText") or "").strip()
    if raw_tables and not tables:
        tables = [raw_tables]

    # Identify critical/trailing constraints & negative conditions across full question text & paragraphs
    conditions: list[str] = []
    for line in re.split(r"(?<=[.?!])\s+|\n+", raw_q):
        s = line.strip()
        if s and _CONSTRAINT_RE.search(s) and s not in conditions:
            conditions.append(s)

    sections: list[str] = []
    if headings:
        sections.append("[SECTION 1: HEADINGS & INSTRUCTIONS]\n" + "\n".join(f"- {h}" for h in headings))
    sections.append("[SECTION 2: FULL QUESTION STATEMENT (COMPLETE TEXT IN ORDER)]\n" + (raw_q or "\n\n".join(paragraphs)))
    if paragraphs and len(paragraphs) > 1:
        sections.append(
            "[SECTION 3: PARAGRAPHS IN ORDER]\n"
            + "\n\n".join(f"Paragraph {i + 1}: {p}" for i, p in enumerate(paragraphs))
        )
    if code_blocks:
        sections.append(
            "[SECTION 4: CODE BLOCKS (PRESERVE WHITESPACE & INDENTATION)]\n"
            + "\n\n".join(f"Code Block {i + 1}:\n```\n{cb}\n```" for i, cb in enumerate(code_blocks))
        )
    if tables:
        sections.append(
            "[SECTION 5: TABLES (ROW | COLUMN RELATIONSHIPS)]\n"
            + "\n\n".join(f"Table {i + 1}:\n{tb}" for i, tb in enumerate(tables))
        )
    if conditions:
        sections.append(
            "[SECTION 6: KEY CONDITIONS, CONSTRAINTS & NEGATIVE WORDING (INCLUDING TRAILING CONDITIONS)]\n"
            + "\n".join(f"- {c}" for c in conditions)
        )

    formatted_context = "\n\n".join(sections)

    # Completeness verification: ensure full raw text / code / tables / options are all represented
    dom_truncated = bool(data.get("truncated", False))
    widgets = data.get("answerWidgets") or blanks
    has_items = bool(canonical_options or widgets)
    has_body = bool(raw_q or paragraphs or code_blocks or tables)
    all_code_present = all(cb in formatted_context for cb in code_blocks)
    all_tables_present = all(tb in formatted_context for tb in tables)
    completeness_ok = (not dom_truncated) and has_items and has_body and all_code_present and all_tables_present

    omitted_reason = ""
    if dom_truncated:
        omitted_reason = "DOM extraction reported truncated question content."
    elif not has_body:
        omitted_reason = "Extracted question statement is empty."
    elif not has_items:
        omitted_reason = "No visible MCQ options or answer input fields detected."
    elif not all_code_present or not all_tables_present:
        omitted_reason = "One or more code blocks or tables could not be preserved in prompt context."

    return LongQuestionContext(
        headings_and_instructions=headings,
        paragraphs=paragraphs,
        code_blocks=code_blocks,
        tables=tables,
        conditions_and_constraints=conditions,
        formatted_context=formatted_context,
        completeness_ok=completeness_ok,
        omitted_reason=omitted_reason,
    )


@dataclass
class MCQSolveResult:
    ok: bool
    question_type: str = "MCQ"
    question_number: str = ""
    question_fingerprint: str = ""
    selected_ids: list[int] = field(default_factory=list)
    fill_values: list[str] = field(default_factory=list)
    selection_summary: str = ""
    reasoning: str = ""
    confidence: float = 0.0
    ambiguity_detected: bool = False
    needs_manual_review: bool = False
    review_only_pending: bool = False
    raw_options: list[dict[str, Any]] = field(default_factory=list)
    diagnostics: McqCompletenessDiagnostics = field(default_factory=McqCompletenessDiagnostics)
    submitted: bool = False
    pending_confirmation: bool = False
    cancelled: bool = False
    invalid_key: bool = False
    failure_stage: str = ""
    error: str = ""
    elapsed_s: float = 0.0


def reconcile_option_ids_and_texts(
    valid_ids: list[int],
    sel_texts: list[str],
    canonical_options: list[CanonicalOption],
    reasoning_summary: str = "",
    is_multi: bool = False,
) -> tuple[bool, list[int], str, str]:
    """Validate returned IDs against exact option texts with one controlled reconciliation pass.

    Returns `(ok, resolved_ids, validation_status, error_reason)`.
    """
    opt_by_id = {opt.option_id: opt for opt in canonical_options}
    if not valid_ids:
        return False, [], "REJECTED_EMPTY_IDS", "No option IDs returned."
    if any(oid not in opt_by_id for oid in valid_ids):
        return False, [], "REJECTED_OUT_OF_RANGE", f"Returned option IDs {valid_ids} not in current options."
    if not is_multi and len(valid_ids) > 1:
        return False, [], "REJECTED_CARDINALITY", f"Single-select question received multiple IDs: {valid_ids}."

    if not sel_texts:
        return True, valid_ids, "ACCEPTED_BY_ID", ""

    # Check if every returned ID's canonical option matches the returned texts (exact first, then collision-free math norm)
    id_matches_strict = True
    id_matches_math = True
    if len(sel_texts) != len(valid_ids):
        id_matches_strict = False
        id_matches_math = False
    else:
        for oid, txt in zip(valid_ids, sel_texts):
            opt = opt_by_id[oid]
            raw_txt = str(txt).strip()
            norm_txt = normalize_for_match(raw_txt)
            if raw_txt != opt.exact_text and norm_txt != opt.normalized_text:
                id_matches_strict = False
                # Check mathematical equivalence (e.g. "7⁻¹ mod 26" vs line-broken "7\n-\n1\nmod\n26" duplicated)
                _, txt_flat = math_comparison_variants(raw_txt)
                _, opt_flat = math_comparison_variants(opt.exact_text)
                if not (txt_flat and opt_flat and txt_flat == opt_flat):
                    id_matches_math = False
                    break
                # Ensure flattened math form does NOT collide with another option (e.g. literal "7 - 1" vs "7^-1")
                other_collisions = [
                    o.option_id
                    for o in canonical_options
                    if o.option_id != oid and math_comparison_variants(o.exact_text)[1] == txt_flat
                ]
                if other_collisions:
                    id_matches_math = False
                    break

    if id_matches_strict:
        return True, valid_ids, "ACCEPTED_EXACT", ""
    if id_matches_math:
        return True, valid_ids, "ACCEPTED_MATH_NORMALIZED", ""

    # Controlled reconciliation: exact-only text mapping (no substring guessing!)
    text_candidates: list[list[int]] = [
        find_exact_id_candidates(t, canonical_options) for t in sel_texts
    ]
    if all(len(c) == 1 for c in text_candidates):
        resolved_text_ids = [c[0] for c in text_candidates]
        if len(set(resolved_text_ids)) == len(resolved_text_ids):
            # Check if classic 1-based off-by-one (e.g., ids=[1] when text uniquely matches id=0)
            is_one_based_shift = valid_ids == [tid + 1 for tid in resolved_text_ids]
            norm_reason = normalize_for_match(reasoning_summary)
            if is_one_based_shift and norm_reason:
                cited_text = opt_by_id[resolved_text_ids[0]].normalized_text
                contradicted_text = opt_by_id[valid_ids[0]].normalized_text
                if cited_text and cited_text in norm_reason and contradicted_text not in norm_reason:
                    return True, resolved_text_ids, "RECONCILED_ONE_BASED", ""
            return (
                False,
                [],
                "REJECTED_CONTRADICTION",
                f"Option ID/text mismatch: ids={valid_ids} vs texts={resolved_text_ids}; manual review required.",
            )

    if any(len(c) > 1 for c in text_candidates):
        return (
            False,
            [],
            "REJECTED_DUPLICATE_AMBIGUOUS",
            f"Ambiguous duplicate option text for ids={valid_ids}; manual review required.",
        )

    return (
        False,
        [],
        "REJECTED_CONTRADICTION",
        f"Option ID/text mismatch: ids={valid_ids} could not be reconciled with texts={sel_texts}; manual review required.",
    )


def apply_reviewed_mcq_selection(tab: Any, result: MCQSolveResult) -> tuple[bool, str]:
    """Apply a previously generated Review Mode selection after verifying question fingerprint."""
    if tab is None:
        return False, "No active browser tab."
    try:
        fresh = extract_mcq_and_blanks(tab)
    except Exception as exc:
        return False, f"DOM extraction failed: {exc}"

    if result.question_fingerprint and compute_question_fingerprint(fresh) != result.question_fingerprint:
        return False, "Question changed on page before confirmation; aborted selection."

    if result.fill_values:
        ok = fill_input_blanks(tab, result.fill_values)
        return (ok, "" if ok else "Failed to fill input blanks.")

    options = fresh.get("options") or result.raw_options
    for oid in result.selected_ids:
        rect = options[oid].get("rect") if 0 <= oid < len(options) else None
        click_option_by_id(tab, oid, rect)

    clear_unintended_selections(tab, result.selected_ids, options)
    exact_ok, exact_err = verify_exact_selection(tab, result.selected_ids, len(options))
    if not exact_ok:
        return False, exact_err
    return True, ""


LOW_CONFIDENCE_THRESHOLD = 0.55


def _build_mcq_prompt(
    ctx: LongQuestionContext,
    classification: QuestionClassification,
    canonical_options: list[CanonicalOption],
) -> str:
    """Build a question-type-aware structured prompt enforcing complete analysis."""
    q_type = classification.question_type
    options_formatted = "\n".join(
        f"ID {opt.option_id}: {opt.exact_text}" for opt in canonical_options
    )
    widgets_formatted = "\n".join(
        f"BLANK_{w.widget_id} (type={w.input_type}, name={w.name or '-'}, id={w.dom_id or '-'}, placeholder={w.placeholder!r}, label={w.aria_label!r})"
        for w in classification.answer_widgets
    )

    if q_type in CODE_OUTPUT_TYPES and not classification.has_options:
        return (
            "You are a precision NxtWave CCBP Python / Code-Output verification engine.\n"
            "Analyze the complete program below step by step and compute the EXACT output or traced result.\n"
            f"DETECTED QUESTION TYPE: {q_type.value}\n"
            f"\n{ctx.formatted_context}\n"
            f"\nTARGET ANSWER WIDGET:\n{widgets_formatted or 'Text answer box'}\n"
            "\nCRITICAL PYTHON CODE-OUTPUT RULES:\n"
            "1. Execute mentally line-by-line preserving exact indentation, loop bounds (e.g. range(start, stop)), variable mutations, lists/tuples/dicts/sets/strings, slicing, functions, recursion, conditions, comprehensions, operators, and type conversions.\n"
            "2. Check for exceptions or syntax errors (ZeroDivisionError, IndexError, KeyError, TypeError, ValueError, SyntaxError, try/except/finally).\n"
            "3. Handle multiple print() statements in exact line order (respecting sep= and end=).\n"
            "4. Strictly distinguish printed stdout output vs the final return/expression value when nothing is printed.\n"
            "5. Put the EXACT final answer string inside \"answer\" preserving brackets, spaces, quotes, and newlines exactly as printed.\n"
            "6. If code is incomplete, contradictory, or genuinely ambiguous, set ambiguity_detected=true, needs_manual_review=true, and confidence < 0.5.\n"
            "Return ONLY this JSON object:\n"
            "{\n"
            f'  "question_type": "{q_type.value}",\n'
            '  "answer": "exact output string",\n'
            '  "reasoning": "concise line-by-line trace verifying every iteration and print statement",\n'
            '  "confidence": 0.99,\n'
            '  "ambiguity_detected": false,\n'
            '  "needs_manual_review": false\n'
            "}"
        )

    if q_type == QuestionType.FILL_IN_THE_BLANK:
        return (
            "You are a precision NxtWave CCBP Python/CS/Aptitude fill-in-the-blank solver.\n"
            f"DETECTED QUESTION TYPE: {q_type.value} ({len(classification.answer_widgets)} blank(s))\n"
            f"\n{ctx.formatted_context}\n"
            f"\nORDERED BLANKS (provide one value per blank in exact order):\n{widgets_formatted or '(None)'}\n"
            "\nCRITICAL FILL-IN-THE-BLANK RULES:\n"
            "1. Provide an entry in fill_values for EVERY blank above in exact index order (length must equal blank count).\n"
            "2. Handle numeric, identifier, operator, syntax, and whitespace-sensitive values accurately.\n"
            "3. Read all constraints and negative wording carefully; do not invent missing context.\n"
            "4. If genuinely ambiguous or incomplete, set ambiguity_detected=true and needs_manual_review=true.\n"
            "Return ONLY this JSON object:\n"
            "{\n"
            '  "question_type": "FILL_IN_THE_BLANK",\n'
            '  "fill_values": ["value_for_blank_0"],\n'
            '  "reasoning_summary": "concise verification for each blank",\n'
            '  "confidence": 0.96,\n'
            '  "ambiguity_detected": false,\n'
            '  "needs_manual_review": false\n'
            "}"
        )

    if not classification.has_options:
        return (
            "You are a precision NxtWave CCBP Python/CS/Aptitude solver.\n"
            f"DETECTED QUESTION TYPE: {q_type.value}\n"
            f"\n{ctx.formatted_context}\n"
            f"\nTARGET ANSWER WIDGET:\n{widgets_formatted or '(None)'}\n"
            "\nRULES:\n"
            "1. Read every condition, table, math symbol, and negative constraint completely.\n"
            "2. For NUMERICAL, return the exact numeric answer (integer, decimal, or specified form).\n"
            "3. For TRUE_FALSE, return exactly True or False.\n"
            "4. For MATHEMATICAL_EXPRESSION, preserve exact symbols, signs, and precedence.\n"
            "5. If ambiguous or incomplete, set ambiguity_detected=true and needs_manual_review=true.\n"
            "Return ONLY this JSON object:\n"
            "{\n"
            f'  "question_type": "{q_type.value}",\n'
            '  "answer": "exact concise answer",\n'
            '  "reasoning": "concise step-by-step verification",\n'
            '  "confidence": 0.95,\n'
            '  "ambiguity_detected": false,\n'
            '  "needs_manual_review": false\n'
            "}"
        )

    selection_rule = (
        "CHECKBOX / MULTIPLE-SELECT: evaluate every option independently; include ALL correct 0-based IDs (may be 1 or more)."
        if classification.is_multi
        else "RADIO / SINGLE-SELECT: evaluate every option independently and return EXACTLY ONE 0-based ID."
    )
    return (
        "You are a precision NxtWave CCBP Python/CS/Aptitude exam solver.\n"
        f"DETECTED QUESTION TYPE: {q_type.value}\n"
        "Solve the complete question below carefully and return ONLY a single valid JSON object.\n"
        f"\n{ctx.formatted_context}\n"
        f"\n[SECTION 7: EXTRACTED OPTIONS (0-based IDs in exact DOM order)]\n{options_formatted or '(None)'}\n"
        f"\nSELECTION MODE: {selection_rule}\n"
        "\nMANDATORY REASONING RULES:\n"
        "1. Read EVERY section completely, paying particular attention to constraints and conditions near the END.\n"
        "2. Check carefully for negative wording (NOT, EXCEPT, INCORRECT, FALSE, DOES NOT, NEVER).\n"
        "3. Evaluate EVERY option independently before deciding; distinguish correct from incorrect statements.\n"
        "4. For code-output/trace questions, trace execution line-by-line (variables, types, loops, slicing, scope, exceptions) preserving whitespace.\n"
        "5. For table-based and math questions, preserve row-to-column relationships, signs, exponents, and modulo operators.\n"
        "6. Never assume ID 0 is correct, never invent an option ID, and never select solely by position.\n"
        "7. If the question is genuinely ambiguous or incomplete, set ambiguity_detected=true and needs_manual_review=true.\n"
        "8. Copy exact option text(s) into selected_option_texts matching your selected_option_ids.\n"
        "Return ONLY this JSON schema:\n"
        "{\n"
        f'  "question_type": "{q_type.value}",\n'
        '  "selected_option_ids": [0],\n'
        '  "selected_option_texts": ["exact option text"],\n'
        '  "fill_values": [],\n'
        '  "reasoning_summary": "concise verification of all conditions, code trace, and each option",\n'
        '  "confidence": 0.95,\n'
        '  "ambiguity_detected": false,\n'
        '  "needs_manual_review": false\n'
        "}"
    )


def solve_mcq_or_fill_blank(
    tab: Any | None,
    gemini: GeminiClient,
    confirm_submit: bool = False,
    log: Callable[[str, str], None] | None = None,
    prefetched_data: dict[str, Any] | None = None,
    should_stop: Callable[[], bool] | None = None,
    review_only: bool = False,
) -> MCQSolveResult:
    """Extract, classify, solve via Gemini, strictly validate, and select/fill portal answer.

    Does NOT automatically click Submit unless `confirm_submit=True`.
    """
    if tab is None:
        return MCQSolveResult(ok=False, failure_stage="dom_extraction", error="No active browser tab.")

    start_t = time.time()
    try:
        try:
            tab.bring_to_front()
        except Exception:
            pass

        data = prefetched_data if prefetched_data is not None else extract_mcq_and_blanks(tab)
    except Exception as exc:
        return MCQSolveResult(ok=False, failure_stage="dom_extraction", error=f"DOM extraction failed: {exc}")

    if not isinstance(data, dict):
        return MCQSolveResult(
            ok=False,
            failure_stage="dom_extraction",
            needs_manual_review=True,
            review_only_pending=True,
            error="DOM extraction returned unexpected non-object payload.",
        )

    raw_options = data.get("options", [])
    canonical_options = canonicalize_options(raw_options)
    options = raw_options
    blanks = data.get("blanks", [])
    question_text = str(data.get("questionText") or "")
    raw_len = int(data.get("rawQuestionLength") or len(question_text))

    ctx = build_long_question_context(data, canonical_options, blanks)
    classification = classify_question(data, canonical_options, blanks)
    is_multi = classification.is_multi
    has_img = classification.has_images
    q_num = extract_question_number(question_text)
    fingerprint = compute_question_fingerprint(data)
    q_kind = classification.question_type.value

    diagnostics = McqCompletenessDiagnostics(
        raw_question_length=raw_len,
        prompt_question_length=len(ctx.formatted_context),
        paragraph_count=len(ctx.paragraphs),
        code_block_count=len(ctx.code_blocks),
        table_count=len(ctx.tables),
        option_count=len(canonical_options),
        extraction_complete=ctx.completeness_ok,
        truncated=bool(data.get("truncated", False)),
        context_limit_reached=False,
        gemini_model=getattr(gemini, "active_model", ""),
        gemini_request_status="not_sent",
        validation_status="pending",
        question_type_classified=q_kind,
    )

    if not ctx.completeness_ok:
        diagnostics.failure_stage = "dom_extraction"
        diagnostics.validation_status = "REJECTED_INCOMPLETE_EXTRACTION"
        if log:
            log("ERROR", f"[dom_extraction] Extraction incomplete (fp={fingerprint[:12]}): {ctx.omitted_reason}")
        return MCQSolveResult(
            ok=False,
            question_type=QuestionType.UNKNOWN.value,
            question_number=q_num,
            question_fingerprint=fingerprint,
            needs_manual_review=True,
            review_only_pending=True,
            diagnostics=diagnostics,
            failure_stage="dom_extraction",
            error=ctx.omitted_reason or "Incomplete extraction: missing question body, options, or input fields.",
            elapsed_s=time.time() - start_t,
        )

    if classification.question_type == QuestionType.UNKNOWN or (
        classification.requires_manual_review and classification.confidence < LOW_CONFIDENCE_THRESHOLD
    ):
        diagnostics.failure_stage = "classification"
        diagnostics.validation_status = "LOW_CONFIDENCE_CLASSIFICATION"
        reason_txt = "; ".join(classification.reasons) or "Unrecognized question structure."
        if log:
            log("WARNING", f"[classification] Low confidence ({classification.confidence:.2f}, type={q_kind}, fp={fingerprint[:12]}): {reason_txt}")
        return MCQSolveResult(
            ok=False,
            question_type=q_kind,
            question_number=q_num,
            question_fingerprint=fingerprint,
            confidence=classification.confidence,
            ambiguity_detected=True,
            needs_manual_review=True,
            review_only_pending=True,
            diagnostics=diagnostics,
            failure_stage="classification",
            error=f"Low classification confidence ({q_kind}): {reason_txt} Entering safe Review Mode.",
            elapsed_s=time.time() - start_t,
        )

    if log:
        log(
            "INFO",
            f"Classified {q_kind} (conf={classification.confidence:.2f}) | fp={fingerprint[:12]} | "
            f"options={len(canonical_options)} | widgets={len(classification.answer_widgets)} | "
            f"code_blocks={len(ctx.code_blocks)} | tables={len(ctx.tables)}",
        )
        for opt in canonical_options:
            log("INFO", f"  Option ID {opt.option_id}: orig={opt.exact_text[:120]!r} | norm={opt.normalized_text[:120]!r}")

    screenshot_b64: str | None = None
    if has_img or bool(ctx.tables):
        try:
            ss_bytes = tab.screenshot(type="jpeg", quality=60)
            screenshot_b64 = base64.b64encode(ss_bytes).decode("utf-8")
        except Exception:
            screenshot_b64 = None

    prompt = _build_mcq_prompt(ctx, classification, canonical_options)

    is_long_or_complex = raw_len > 1200 or bool(ctx.code_blocks) or bool(ctx.tables)
    desired_output_tokens = 2048 if is_long_or_complex else 1024
    desired_thinking_budget = 2048 if is_long_or_complex else 1024

    if hasattr(gemini, "check_context_fit"):
        fits, est_tokens, in_limit = gemini.check_context_fit(
            prompt, reserved_output_tokens=desired_output_tokens
        )
        diagnostics.estimated_prompt_tokens = est_tokens
        diagnostics.model_input_token_limit = in_limit
        if not fits:
            diagnostics.context_limit_reached = True
            diagnostics.gemini_request_status = "aborted_context_limit"
            diagnostics.validation_status = "REJECTED_CONTEXT_LIMIT"
            diagnostics.failure_stage = "classification"
            err_msg = (
                f"Question exceeds model context capacity ({est_tokens} est. tokens + {desired_output_tokens} output > {in_limit}); "
                "entering Review Mode without truncating."
            )
            if log:
                log("WARNING", err_msg)
            return MCQSolveResult(
                ok=False,
                question_type=q_kind,
                question_number=q_num,
                question_fingerprint=fingerprint,
                needs_manual_review=True,
                review_only_pending=True,
                diagnostics=diagnostics,
                failure_stage="classification",
                error=err_msg,
                elapsed_s=time.time() - start_t,
            )

    if should_stop and should_stop():
        return MCQSolveResult(ok=False, cancelled=True, diagnostics=diagnostics, error="Stopped by emergency/user cancellation.")

    # Call AI with structured JSON mode + up to 1 bounded repair retry on malformed/invalid schema output
    validated: dict[str, Any] = {}
    valid_err = ""
    last_resp: Any = None
    max_parse_attempts = 2
    cur_prompt = prompt

    for attempt_idx in range(max_parse_attempts):
        if should_stop and should_stop():
            diagnostics.gemini_request_status = "cancelled"
            return MCQSolveResult(
                ok=False,
                question_type=q_kind,
                question_number=q_num,
                question_fingerprint=fingerprint,
                cancelled=True,
                diagnostics=diagnostics,
                error="Stopped during AI generation; no browser action performed.",
            )

        resp = gemini.call_ai(
            cur_prompt,
            images_b64=screenshot_b64,
            max_timeout=25.0,
            thinking_budget=desired_thinking_budget,
            max_output_tokens=desired_output_tokens,
            response_mime_type="application/json",
        )
        last_resp = resp
        diagnostics.gemini_model = getattr(resp, "model", diagnostics.gemini_model)

        if should_stop and should_stop():
            diagnostics.gemini_request_status = "cancelled"
            return MCQSolveResult(
                ok=False,
                question_type=q_kind,
                question_number=q_num,
                question_fingerprint=fingerprint,
                cancelled=True,
                diagnostics=diagnostics,
                error="Stopped during AI generation; no browser action performed.",
            )
        if resp.invalid_key:
            diagnostics.gemini_request_status = "invalid_key"
            diagnostics.failure_stage = "ai_generation"
            return MCQSolveResult(
                ok=False,
                question_type=q_kind,
                invalid_key=True,
                diagnostics=diagnostics,
                failure_stage="ai_generation",
                error=resp.error,
                elapsed_s=time.time() - start_t,
            )
        if not resp.text:
            diagnostics.gemini_request_status = f"error:{resp.error or 'empty'}"
            diagnostics.failure_stage = "ai_generation"
            return MCQSolveResult(
                ok=False,
                question_type=q_kind,
                question_number=q_num,
                question_fingerprint=fingerprint,
                needs_manual_review=True,
                review_only_pending=True,
                diagnostics=diagnostics,
                failure_stage="ai_generation",
                error=resp.error or "AI did not respond in time.",
                elapsed_s=time.time() - start_t,
            )

        diagnostics.gemini_request_status = f"ok:{getattr(resp, 'finish_reason', '') or 'STOP'}"
        parsed = parse_ai_json(resp.text)
        if parsed is None:
            valid_ok = False
            valid_err = "AI response could not be parsed as valid JSON."
            stage_err = "parsing"
        else:
            valid_ok, validated, valid_err = validate_typed_response_payload(
                parsed,
                expected_type=classification.question_type.value,
                num_options=len(canonical_options),
                has_widgets=classification.has_widgets,
                is_multi=is_multi,
                widgets=classification.answer_widgets,
            )
            stage_err = "validation"

        if valid_ok:
            break

        if attempt_idx + 1 < max_parse_attempts:
            if log:
                log("WARNING", f"[{stage_err}] Attempt {attempt_idx + 1} invalid ({valid_err}); retrying once with schema reminder.")
            cur_prompt = (
                f"{prompt}\n\n"
                f"[FORMAT REPAIR NOTICE: Your previous response failed validation with error: {valid_err}. "
                f"Respond strictly with ONLY valid JSON matching the schema for {q_kind}.]"
            )
            continue

        trunc_note = " (response truncated at MAX_TOKENS)" if getattr(last_resp, "truncated", False) else ""
        diagnostics.truncated = diagnostics.truncated or bool(getattr(last_resp, "truncated", False))
        diagnostics.failure_stage = stage_err
        diagnostics.validation_status = f"REJECTED:{valid_err}{trunc_note}"
        if log:
            log("ERROR", f"[{stage_err}] Validation REJECTED (fp={fingerprint[:12]}): {valid_err}{trunc_note}")
        return MCQSolveResult(
            ok=False,
            question_type=q_kind,
            question_number=q_num,
            question_fingerprint=fingerprint,
            needs_manual_review=True,
            review_only_pending=True,
            diagnostics=diagnostics,
            failure_stage=stage_err,
            error=f"Invalid model response rejected: {valid_err}{trunc_note}",
            elapsed_s=time.time() - start_t,
        )

    reasoning = validated["reasoning_summary"]
    confidence = validated["confidence"]
    ambiguity = validated["ambiguity_detected"]
    manual_review = validated["needs_manual_review"] or (confidence < LOW_CONFIDENCE_THRESHOLD)
    fill_values = validated["fill_values"]
    valid_ids = validated["selected_option_ids"]
    sel_texts = validated["selected_option_texts"]

    if (not canonical_options) and classification.has_widgets and fill_values:
        diagnostics.validation_status = "ACCEPTED_WIDGET_ANSWER" if not (ambiguity or manual_review) else "REJECTED_AMBIGUOUS_ANSWER"
        if ambiguity or manual_review:
            diagnostics.failure_stage = "validation"
            return MCQSolveResult(
                ok=False,
                question_type=q_kind,
                question_number=q_num,
                question_fingerprint=fingerprint,
                fill_values=fill_values,
                reasoning=reasoning,
                confidence=confidence,
                ambiguity_detected=True,
                needs_manual_review=True,
                review_only_pending=True,
                diagnostics=diagnostics,
                failure_stage="validation",
                error="Ambiguous or low-confidence answer; manual review requested.",
                elapsed_s=time.time() - start_t,
            )
        summary_label = (
            f"Proposed output: {fill_values[0][:60]}"
            if len(fill_values) == 1 and classification.expects_free_text_answer
            else f"Proposed blanks: {fill_values}"
        )
        applied_summary = (
            f"Output: {fill_values[0][:60]}"
            if len(fill_values) == 1 and classification.expects_free_text_answer
            else f"Filled {len(fill_values)} blank(s)"
        )
        if review_only:
            return MCQSolveResult(
                ok=True,
                question_type=q_kind,
                question_number=q_num,
                question_fingerprint=fingerprint,
                fill_values=fill_values,
                selection_summary=summary_label,
                reasoning=reasoning,
                confidence=confidence,
                review_only_pending=True,
                diagnostics=diagnostics,
                pending_confirmation=True,
                elapsed_s=time.time() - start_t,
            )
        preserve_ws = classification.question_type in CODE_OUTPUT_TYPES or classification.is_fill_in_blank
        filled = fill_input_blanks(tab, fill_values, preserve_whitespace=preserve_ws)
        if not filled:
            diagnostics.failure_stage = "answer_mapping"
        submitted = False
        if filled and confirm_submit and not (should_stop and should_stop()):
            submitted = bool(click_submit_or_next(tab, "submit"))
        return MCQSolveResult(
            ok=filled,
            question_type=q_kind,
            question_number=q_num,
            question_fingerprint=fingerprint,
            fill_values=fill_values,
            selection_summary=applied_summary if filled else "Failed to fill input field",
            reasoning=reasoning,
            confidence=confidence,
            diagnostics=diagnostics,
            failure_stage="" if filled else "answer_mapping",
            submitted=submitted,
            pending_confirmation=filled and not submitted,
            elapsed_s=time.time() - start_t,
            error="" if filled else "Failed to fill input answer box.",
        )

    # Controlled reconciliation of returned IDs and returned option texts
    recon_ok, resolved_ids, recon_status, recon_err = reconcile_option_ids_and_texts(
        valid_ids=valid_ids,
        sel_texts=sel_texts,
        canonical_options=canonical_options,
        reasoning_summary=reasoning,
        is_multi=is_multi,
    )
    if log:
        norm_gemini_texts = [normalize_math_expression(t) for t in sel_texts]
        log(
            "INFO" if recon_ok else "ERROR",
            f"Validation {recon_status} (fp={fingerprint[:12]}): gemini_ids={valid_ids}, "
            f"gemini_texts={sel_texts}, norm_gemini_texts={norm_gemini_texts}, resolved_ids={resolved_ids}"
            + (f", reason={recon_err}" if recon_err else ""),
        )

    diagnostics.validation_status = recon_status
    if not recon_ok:
        diagnostics.failure_stage = "answer_mapping"
        return MCQSolveResult(
            ok=False,
            question_type=q_kind,
            question_number=q_num,
            question_fingerprint=fingerprint,
            reasoning=reasoning,
            confidence=confidence,
            ambiguity_detected=True,
            needs_manual_review=True,
            review_only_pending=True,
            diagnostics=diagnostics,
            failure_stage="answer_mapping",
            error=recon_err,
            elapsed_s=time.time() - start_t,
        )
    valid_ids = resolved_ids

    # Guard against stale question navigation during Gemini request
    if prefetched_data is None:
        try:
            fresh_check = extract_mcq_and_blanks(tab)
            if fresh_check and (fresh_check.get("options") or fresh_check.get("blanks")):
                if compute_question_fingerprint(fresh_check) != fingerprint:
                    err = "Question changed on page during AI generation; aborted to prevent stale selection."
                    if log:
                        log("WARNING", err)
                    diagnostics.validation_status = "REJECTED_STALE_QUESTION"
                    diagnostics.failure_stage = "answer_mapping"
                    return MCQSolveResult(
                        ok=False,
                        question_type=q_kind,
                        question_number=q_num,
                        question_fingerprint=fingerprint,
                        needs_manual_review=True,
                        review_only_pending=True,
                        diagnostics=diagnostics,
                        failure_stage="answer_mapping",
                        error=err,
                        elapsed_s=time.time() - start_t,
                    )
        except Exception:
            pass

    if ambiguity or manual_review:
        diagnostics.validation_status = "REJECTED_AMBIGUOUS"
        diagnostics.failure_stage = "validation"
        sel_desc = ", ".join(f"[{oid}] {options[oid].get('text', '')[:30]}" for oid in valid_ids)
        return MCQSolveResult(
            ok=False,
            question_type=q_kind,
            question_number=q_num,
            question_fingerprint=fingerprint,
            selected_ids=valid_ids,
            selection_summary=f"Uncertain: {sel_desc}",
            reasoning=reasoning,
            confidence=confidence,
            ambiguity_detected=True,
            needs_manual_review=True,
            review_only_pending=True,
            diagnostics=diagnostics,
            failure_stage="validation",
            error="Question flagged as ambiguous or low confidence; entering safe Review Mode.",
            elapsed_s=time.time() - start_t,
        )

    sel_desc = ", ".join(f"[{oid}] {options[oid].get('text', '')[:30]}" for oid in valid_ids)

    if review_only:
        return MCQSolveResult(
            ok=True,
            question_type=q_kind,
            question_number=q_num,
            question_fingerprint=fingerprint,
            selected_ids=valid_ids,
            selection_summary=f"Review: {sel_desc}",
            reasoning=reasoning,
            confidence=confidence,
            review_only_pending=True,
            raw_options=options,
            diagnostics=diagnostics,
            pending_confirmation=True,
            elapsed_s=time.time() - start_t,
        )

    for oid in valid_ids:
        if should_stop and should_stop():
            return MCQSolveResult(
                ok=False,
                question_type=q_kind,
                question_number=q_num,
                question_fingerprint=fingerprint,
                cancelled=True,
                diagnostics=diagnostics,
                error="Stopped before completing option selection.",
            )
        opt = options[oid]
        click_option_by_id(tab, oid, opt.get("rect"))

    clear_unintended_selections(tab, valid_ids, options)
    exact_ok, exact_err = verify_exact_selection(tab, valid_ids, len(options))
    if not exact_ok:
        diagnostics.validation_status = "REJECTED_DOM_SELECTION_MISMATCH"
        diagnostics.failure_stage = "answer_mapping"
        return MCQSolveResult(
            ok=False,
            question_type=q_kind,
            question_number=q_num,
            question_fingerprint=fingerprint,
            selected_ids=valid_ids,
            selection_summary="Selection verification failed",
            reasoning=reasoning,
            confidence=confidence,
            needs_manual_review=True,
            review_only_pending=True,
            diagnostics=diagnostics,
            failure_stage="answer_mapping",
            error=exact_err or "Failed to verify exact DOM selection.",
            elapsed_s=time.time() - start_t,
        )

    submitted = False
    if confirm_submit and not (should_stop and should_stop()):
        submitted = bool(click_submit_or_next(tab, "submit"))

    return MCQSolveResult(
        ok=True,
        question_type=q_kind,
        question_number=q_num,
        question_fingerprint=fingerprint,
        selected_ids=valid_ids,
        selection_summary=sel_desc,
        reasoning=reasoning,
        confidence=confidence,
        diagnostics=diagnostics,
        submitted=submitted,
        pending_confirmation=not submitted,
        elapsed_s=time.time() - start_t,
    )
