"""Question structure analysis and 11-type classifier for NxtWave CCBP practice screens."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import re
from typing import Any

from smartsolver.browser.mcq_dom import CanonicalOption, canonicalize_options, normalize_for_match


class QuestionType(str, Enum):
    SINGLE_CHOICE = "SINGLE_CHOICE"
    MULTIPLE_CHOICE = "MULTIPLE_CHOICE"
    TRUE_FALSE = "TRUE_FALSE"
    FILL_IN_THE_BLANK = "FILL_IN_THE_BLANK"
    CODE_OUTPUT = "CODE_OUTPUT"
    CODE_TRACE = "CODE_TRACE"
    OUTPUT_PREDICTION = "OUTPUT_PREDICTION"
    NUMERICAL = "NUMERICAL"
    MATHEMATICAL_EXPRESSION = "MATHEMATICAL_EXPRESSION"
    TEXT_ANSWER = "TEXT_ANSWER"
    UNKNOWN = "UNKNOWN"


CODE_OUTPUT_TYPES: tuple[QuestionType, ...] = (
    QuestionType.CODE_OUTPUT,
    QuestionType.CODE_TRACE,
    QuestionType.OUTPUT_PREDICTION,
)

FREE_TEXT_TYPES: tuple[QuestionType, ...] = (
    QuestionType.CODE_OUTPUT,
    QuestionType.CODE_TRACE,
    QuestionType.OUTPUT_PREDICTION,
    QuestionType.NUMERICAL,
    QuestionType.MATHEMATICAL_EXPRESSION,
    QuestionType.TEXT_ANSWER,
)


@dataclass(frozen=True)
class AnswerWidget:
    """Normalized representation of a non-editor input, textarea, or contenteditable target."""

    widget_id: int
    tag_name: str = "input"
    input_type: str = "text"
    name: str = ""
    dom_id: str = ""
    aria_label: str = ""
    placeholder: str = ""
    value: str = ""
    in_question_container: bool = False


@dataclass
class QuestionClassification:
    """Structured classification outcome guiding prompt construction and validation."""

    question_type: QuestionType
    confidence: float
    is_multi: bool = False
    has_options: bool = False
    has_widgets: bool = False
    has_code: bool = False
    has_tables: bool = False
    has_images: bool = False
    code_sources: list[str] = field(default_factory=list)
    explicit_blank_markers: int = 0
    requires_manual_review: bool = False
    reasons: list[str] = field(default_factory=list)
    answer_widgets: list[AnswerWidget] = field(default_factory=list)

    @property
    def is_fill_in_blank(self) -> bool:
        return self.question_type == QuestionType.FILL_IN_THE_BLANK

    @property
    def expects_free_text_answer(self) -> bool:
        return (not self.has_options) and self.has_widgets and (self.question_type != QuestionType.FILL_IN_THE_BLANK)

    @property
    def display_label(self) -> str:
        if self.question_type == QuestionType.FILL_IN_THE_BLANK:
            n = len(self.answer_widgets)
            return f"FILL_IN_THE_BLANK ({n} Blank{'s' if n != 1 else ''})"
        if self.has_options:
            return f"{self.question_type.value} ({len(self.reasons) and self.reasons[0] or 'Options'})"
        return self.question_type.value


_EXPLICIT_BLANK_RE = re.compile(
    r"(___{2,}|\[blank\]|<blank>|\(blank\)|\[___BLANK_\d+___\])",
    re.IGNORECASE,
)
_FITB_PHRASE_RE = re.compile(
    r"\b(fill in the blanks?|complete the (?:missing|code|statement)|missing (?:part|value|word|line|code)|replace the blank)\b",
    re.IGNORECASE,
)
_CODE_OUTPUT_PHRASE_RE = re.compile(
    r"\b(what (?:will be|is) the (?:output|printed|result)|output of the (?:given|following|above|below)?\s*(?:python\s*)?(?:code|program|snippet)|printed to (?:the )?(?:console|stdout)|displays? as output)\b",
    re.IGNORECASE,
)
_OUTPUT_PREDICTION_PHRASE_RE = re.compile(
    r"\b(predict the output|expected output|resulting output)\b",
    re.IGNORECASE,
)
_CODE_TRACE_PHRASE_RE = re.compile(
    r"\b(trace(?: the)?|value of\s+\w+\s+after|final value of|what does .* return|return value|how many times (?:will|does)|order of execution|evaluate(?:s)? to)\b",
    re.IGNORECASE,
)
_TRUE_FALSE_PHRASE_RE = re.compile(
    r"\b(true or false|state true\s*(?:/|or)\s*false|is (?:this|the statement) true)\b",
    re.IGNORECASE,
)
_MATH_PHRASE_RE = re.compile(
    r"\b(simplify|derivative|integral|matrix|equation|solve for|modulus|mod\s+\d+|polynomial|logarithm|coefficient|evaluate the expression|math(?:ematical)? expression)\b",
    re.IGNORECASE,
)
_MATH_SYMBOL_RE = re.compile(r"(\\(?:frac|sqrt|bmod|pmod|sum|int)|[⁰¹²³⁴⁵⁶⁷⁸⁹×÷≤≥≠≡∑∫]|(?:\w+\^\d+))")
_NUMERICAL_PHRASE_RE = re.compile(
    r"\b(how many|calculate(?: the)?|compute(?: the)?|find the (?:number|count|sum|product|total|average|percentage|value)|total number of|enter (?:an? )?(?:integer|number|decimal|numeric))\b",
    re.IGNORECASE,
)
_INLINE_CODE_CUE_RE = re.compile(
    r"(^|\n)\s*(?:def\s+\w+|class\s+\w+|for\s+\w+\s+in\s+|while\s+.+:|if\s+.+:|print\s*\(|import\s+\w+|from\s+\w+\s+import\s+|\w+\s*=\s*(?:\[|\{|\(|\"|'|range\(|\d+))",
    re.MULTILINE,
)
_NUMERIC_TEXT_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:\s*%)?$")


def _extract_widgets(data: dict[str, Any], blanks: list[dict[str, Any]]) -> list[AnswerWidget]:
    raw_list = data.get("answerWidgets")
    if not isinstance(raw_list, list) or not raw_list:
        raw_list = blanks
    widgets: list[AnswerWidget] = []
    for idx, item in enumerate(raw_list or []):
        if not isinstance(item, dict):
            continue
        widgets.append(
            AnswerWidget(
                widget_id=int(item.get("id", idx)),
                tag_name=str(item.get("tagName") or ("textarea" if item.get("inputType") == "textarea" else "input")).lower(),
                input_type=str(item.get("inputType") or "text").lower(),
                name=str(item.get("name") or "").strip(),
                dom_id=str(item.get("domId") or "").strip(),
                aria_label=str(item.get("ariaLabel") or "").strip(),
                placeholder=str(item.get("placeholder") or "").strip(),
                value=str(item.get("value") or ""),
                in_question_container=bool(item.get("inQuestionContainer", False)),
            )
        )
    return widgets


_BOILERPLATE_EDITOR_RE = re.compile(
    r"^\s*(?:#|//)?\s*(?:write your code|start typing|enter your code|type here)\b",
    re.IGNORECASE,
)


def extract_code_evidence(data: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Collect ordered code blocks and their origins (`pre_code`, `ace_editor`, `inline`)."""
    raw_sources = data.get("codeSources")
    editor_referenced = bool(data.get("editorReferenced", False))
    blocks: list[str] = []
    sources: list[str] = []
    if isinstance(raw_sources, list):
        has_pre = any(
            isinstance(e, dict) and str(e.get("source") or "pre_code") == "pre_code" and str(e.get("code") or "").strip()
            for e in raw_sources
        )
        for entry in raw_sources:
            if isinstance(entry, dict):
                code = str(entry.get("code") or "").strip("\r\n")
                src = str(entry.get("source") or "pre_code")
                if not code.strip():
                    continue
                if src in ("ace_editor", "monaco_editor", "cm_editor") and not editor_referenced:
                    if _BOILERPLATE_EDITOR_RE.match(code) or has_pre:
                        continue
                if code not in blocks:
                    blocks.append(code)
                    sources.append(src)
    if not blocks:
        for cb in (data.get("codeBlocks") or []):
            s = str(cb or "").strip("\r\n")
            if s.strip() and not _BOILERPLATE_EDITOR_RE.match(s) and s not in blocks:
                blocks.append(s)
                sources.append("dom_code")
        raw_code = str(data.get("codeText") or "").strip("\r\n")
        if raw_code.strip() and not _BOILERPLATE_EDITOR_RE.match(raw_code) and not blocks:
            blocks.append(raw_code)
            sources.append("code_text")

    q_text = str(data.get("questionText") or "")
    if not blocks and _INLINE_CODE_CUE_RE.search(q_text):
        sources.append("inline_question_text")

    return blocks, sources


def _is_true_false_options(canonical_options: list[CanonicalOption]) -> bool:
    if len(canonical_options) != 2:
        return False
    norms = {normalize_for_match(o.exact_text) for o in canonical_options}
    return norms in ({"true", "false"}, {"yes", "no"}, {"correct", "incorrect"})


def classify_question(
    data: dict[str, Any],
    canonical_options: list[CanonicalOption] | None = None,
    blanks: list[dict[str, Any]] | None = None,
) -> QuestionClassification:
    """Classify extracted portal content across the 11 supported SmartSolver question types."""
    if canonical_options is None:
        canonical_options = canonicalize_options(list(data.get("options") or []))
    if blanks is None:
        blanks = list(data.get("blanks") or data.get("answerWidgets") or [])
    raw_q = str(data.get("questionText") or "").strip()
    paragraphs = [str(p).strip() for p in (data.get("paragraphs") or []) if str(p).strip()]
    tables = [str(t).strip() for t in (data.get("tables") or []) if str(t).strip()]
    if not tables and str(data.get("tablesText") or "").strip():
        tables = [str(data.get("tablesText")).strip()]
    has_img = bool(data.get("hasQuestionImage", False))
    widgets = _extract_widgets(data, blanks)
    code_blocks, code_sources = extract_code_evidence(data)
    has_code = bool(code_blocks or code_sources)

    has_options = len(canonical_options) >= 2
    has_widgets = len(widgets) > 0
    has_body = bool(raw_q or paragraphs or code_blocks or tables)
    dom_truncated = bool(data.get("truncated", False))

    if dom_truncated or not has_body or (not has_options and not has_widgets):
        return QuestionClassification(
            question_type=QuestionType.UNKNOWN,
            confidence=0.1,
            has_options=has_options,
            has_widgets=has_widgets,
            has_code=has_code,
            has_tables=bool(tables),
            has_images=has_img,
            code_sources=code_sources,
            requires_manual_review=True,
            reasons=["Missing question body, options/widgets, or truncated DOM."],
            answer_widgets=widgets,
        )

    # Check explicit blank placeholders carefully BEFORE treating any widget as a blank
    raw_marker_count = int(data.get("explicitBlankPlaceholderCount") or 0)
    # Remove synthetic [___BLANK_N___] markers injected solely for standalone textareas
    q_for_marker_scan = raw_q
    for w in widgets:
        if w.tag_name == "textarea" and not w.in_question_container:
            q_for_marker_scan = q_for_marker_scan.replace(f"[___BLANK_{w.widget_id}___]", " ")
    text_markers = len(_EXPLICIT_BLANK_RE.findall(q_for_marker_scan))
    explicit_blank_markers = max(raw_marker_count, text_markers)
    has_inline_widget = any(w.in_question_container for w in widgets)
    has_fitb_phrase = bool(_FITB_PHRASE_RE.search(q_for_marker_scan))

    has_checkbox_opt = any(opt.input_type == "checkbox" for opt in canonical_options)
    has_radio_opt = any(opt.input_type == "radio" for opt in canonical_options)
    is_multi = (
        (has_checkbox_opt and not has_radio_opt)
        or (not has_radio_opt and (bool(data.get("isMultiSelectHint", False)) or data.get("selectionMode") == "multiple"))
    )

    reasons: list[str] = []

    # Branch A: Question has selectable options (>= 2)
    if has_options:
        if is_multi:
            reasons.append(f"{len(canonical_options)} options; multi-select")
            return QuestionClassification(
                question_type=QuestionType.MULTIPLE_CHOICE,
                confidence=0.96,
                is_multi=True,
                has_options=True,
                has_widgets=has_widgets,
                has_code=has_code,
                has_tables=bool(tables),
                has_images=has_img,
                code_sources=code_sources,
                explicit_blank_markers=explicit_blank_markers,
                reasons=reasons,
                answer_widgets=widgets,
            )

        if _is_true_false_options(canonical_options):
            reasons.append("2 binary options (True/False)")
            return QuestionClassification(
                question_type=QuestionType.TRUE_FALSE,
                confidence=0.98,
                is_multi=False,
                has_options=True,
                has_widgets=has_widgets,
                has_code=has_code,
                has_tables=bool(tables),
                has_images=has_img,
                code_sources=code_sources,
                reasons=reasons,
                answer_widgets=widgets,
            )

        if has_code:
            if _CODE_TRACE_PHRASE_RE.search(raw_q):
                q_t = QuestionType.CODE_TRACE
                reasons.append("Code present with trace/return wording")
            elif _OUTPUT_PREDICTION_PHRASE_RE.search(raw_q):
                q_t = QuestionType.OUTPUT_PREDICTION
                reasons.append("Code present with output prediction wording")
            elif _CODE_OUTPUT_PHRASE_RE.search(raw_q) or "output" in raw_q.lower():
                q_t = QuestionType.CODE_OUTPUT
                reasons.append("Code present with output wording")
            else:
                q_t = QuestionType.CODE_OUTPUT
                reasons.append("Code snippet MCQ")
            return QuestionClassification(
                question_type=q_t,
                confidence=0.93,
                is_multi=False,
                has_options=True,
                has_widgets=has_widgets,
                has_code=True,
                has_tables=bool(tables),
                has_images=has_img,
                code_sources=code_sources,
                reasons=reasons,
                answer_widgets=widgets,
            )

        all_opt_texts = " ".join(o.exact_text for o in canonical_options)
        if _MATH_PHRASE_RE.search(raw_q) or _MATH_SYMBOL_RE.search(raw_q) or _MATH_SYMBOL_RE.search(all_opt_texts):
            reasons.append("Mathematical notation or phrasing detected")
            return QuestionClassification(
                question_type=QuestionType.MATHEMATICAL_EXPRESSION,
                confidence=0.90,
                has_options=True,
                has_widgets=has_widgets,
                has_tables=bool(tables),
                has_images=has_img,
                reasons=reasons,
                answer_widgets=widgets,
            )

        if all(_NUMERIC_TEXT_RE.match(o.exact_text.strip()) for o in canonical_options) or _NUMERICAL_PHRASE_RE.search(raw_q):
            reasons.append("Numeric options or calculation prompt")
            return QuestionClassification(
                question_type=QuestionType.NUMERICAL,
                confidence=0.90,
                has_options=True,
                has_widgets=has_widgets,
                has_tables=bool(tables),
                has_images=has_img,
                reasons=reasons,
                answer_widgets=widgets,
            )

        reasons.append(f"{len(canonical_options)} single-select options")
        return QuestionClassification(
            question_type=QuestionType.SINGLE_CHOICE,
            confidence=0.94,
            has_options=True,
            has_widgets=has_widgets,
            has_tables=bool(tables),
            has_images=has_img,
            reasons=reasons,
            answer_widgets=widgets,
        )

    # Branch B: No selectable options — classify between FILL_IN_THE_BLANK vs Code Output / Text Answer / Numerical
    # Important: a standalone <textarea> WITHOUT explicit blank placeholders must NOT be treated as FILL_IN_THE_BLANK!
    has_standalone_textarea_only = (
        len(widgets) == 1
        and widgets[0].tag_name == "textarea"
        and not widgets[0].in_question_container
    )

    is_actual_fitb = (
        len(widgets) >= 2
        or has_inline_widget
        or explicit_blank_markers > 0
        or (has_fitb_phrase and not _CODE_OUTPUT_PHRASE_RE.search(raw_q) and not has_standalone_textarea_only)
        or (not has_standalone_textarea_only and not has_code and not _CODE_OUTPUT_PHRASE_RE.search(raw_q) and not _NUMERICAL_PHRASE_RE.search(raw_q) and not _MATH_PHRASE_RE.search(raw_q) and not _TRUE_FALSE_PHRASE_RE.search(raw_q) and widgets[0].tag_name == "input" and widgets[0].input_type != "number")
    )
    if has_standalone_textarea_only and explicit_blank_markers == 0 and len(widgets) == 1:
        is_actual_fitb = False

    if is_actual_fitb:
        reasons.append(
            f"Explicit blank slots detected (widgets={len(widgets)}, markers={explicit_blank_markers}, inline={has_inline_widget})"
        )
        return QuestionClassification(
            question_type=QuestionType.FILL_IN_THE_BLANK,
            confidence=0.92,
            has_widgets=True,
            has_code=has_code,
            has_tables=bool(tables),
            has_images=has_img,
            code_sources=code_sources,
            explicit_blank_markers=explicit_blank_markers,
            reasons=reasons,
            answer_widgets=widgets,
        )

    # Non-FITB typed / textarea answer questions:
    if has_code or _CODE_OUTPUT_PHRASE_RE.search(raw_q) or _OUTPUT_PREDICTION_PHRASE_RE.search(raw_q) or _CODE_TRACE_PHRASE_RE.search(raw_q):
        if _CODE_TRACE_PHRASE_RE.search(raw_q) and not _CODE_OUTPUT_PHRASE_RE.search(raw_q):
            q_type = QuestionType.CODE_TRACE
            reasons.append("Code trace / return value prompt with text input")
        elif _OUTPUT_PREDICTION_PHRASE_RE.search(raw_q) and not _CODE_OUTPUT_PHRASE_RE.search(raw_q):
            q_type = QuestionType.OUTPUT_PREDICTION
            reasons.append("Output prediction prompt with text input")
        else:
            q_type = QuestionType.CODE_OUTPUT
            reasons.append("Code output prompt with text/textarea input")
        return QuestionClassification(
            question_type=q_type,
            confidence=0.95,
            has_widgets=True,
            has_code=True,
            has_tables=bool(tables),
            has_images=has_img,
            code_sources=code_sources,
            reasons=reasons,
            answer_widgets=widgets,
        )

    if _TRUE_FALSE_PHRASE_RE.search(raw_q):
        return QuestionClassification(
            question_type=QuestionType.TRUE_FALSE,
            confidence=0.92,
            has_widgets=True,
            has_tables=bool(tables),
            has_images=has_img,
            reasons=["True/False prompt with text input"],
            answer_widgets=widgets,
        )

    if any(w.input_type == "number" for w in widgets):
        return QuestionClassification(
            question_type=QuestionType.NUMERICAL,
            confidence=0.93,
            has_widgets=True,
            has_tables=bool(tables),
            has_images=has_img,
            reasons=["Numeric input widget (<input type=number>)"],
            answer_widgets=widgets,
        )

    if _MATH_PHRASE_RE.search(raw_q) or _MATH_SYMBOL_RE.search(raw_q):
        return QuestionClassification(
            question_type=QuestionType.MATHEMATICAL_EXPRESSION,
            confidence=0.88,
            has_widgets=True,
            has_tables=bool(tables),
            has_images=has_img,
            reasons=["Mathematical expression prompt with text input"],
            answer_widgets=widgets,
        )

    if _NUMERICAL_PHRASE_RE.search(raw_q):
        return QuestionClassification(
            question_type=QuestionType.NUMERICAL,
            confidence=0.90,
            has_widgets=True,
            has_tables=bool(tables),
            has_images=has_img,
            reasons=["Numerical prompt or numeric input"],
            answer_widgets=widgets,
        )

    # Generic standalone textarea or short text response
    return QuestionClassification(
        question_type=QuestionType.TEXT_ANSWER,
        confidence=0.82 if len(raw_q) >= 12 else 0.45,
        has_widgets=True,
        has_tables=bool(tables),
        has_images=has_img,
        requires_manual_review=(len(raw_q) < 12),
        reasons=["Open text-answer widget detected without blank placeholders"],
        answer_widgets=widgets,
    )
