"""AI response parsers and strict type-aware validation for MCQ, Code Output, and Blanks."""

from __future__ import annotations

import json
import re
from typing import Any


def parse_ai_json(raw_text: str | None) -> dict[str, Any] | None:
    """Parse structured JSON response with bounded fallback extraction."""
    if not raw_text:
        return None

    clean = re.sub(r"^```(?:json)?\s*", "", raw_text.strip(), flags=re.IGNORECASE)
    clean = re.sub(r"\s*```$", "", clean.strip())

    try:
        parsed = json.loads(clean, strict=False)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    m = re.search(r"\{[\s\S]*\}", clean)
    if m:
        try:
            parsed = json.loads(m.group(0), strict=False)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass

    fallback: dict[str, Any] = {}
    type_m = re.search(r'"(?:question_type|type)"\s*:\s*"([^"]+)"', clean)
    if type_m:
        fallback["type"] = type_m.group(1)
        fallback["question_type"] = type_m.group(1)

    ans_m = re.search(r'"answer"\s*:\s*"((?:[^"\\]|\\.)*)"', clean)
    if ans_m:
        try:
            fallback["answer"] = json.loads(f'"{ans_m.group(1)}"')
        except Exception:
            fallback["answer"] = ans_m.group(1).replace('\\"', '"').replace("\\n", "\n")

    reason_m = re.search(r'"(?:reasoning_summary|reasoning)"\s*:\s*"((?:[^"\\]|\\.)*)"', clean)
    if reason_m:
        fallback["reasoning"] = reason_m.group(1).replace('\\"', '"')

    ids_m = re.search(r'"selected_option_ids"\s*:\s*\[([^\]]*)\]', clean)
    if ids_m:
        nums = re.findall(r"\d+", ids_m.group(1))
        fallback["selected_option_ids"] = [int(n) for n in nums]
    else:
        fallback["selected_option_ids"] = []

    texts_m = re.search(r'"selected_option_texts"\s*:\s*\[([\s\S]*?)\]', clean)
    if texts_m:
        strs = re.findall(r'"((?:[^"\\]|\\.)*)"', texts_m.group(1))
        fallback["selected_option_texts"] = [s.replace('\\"', '"') for s in strs]
    else:
        fallback["selected_option_texts"] = []

    fills_m = re.search(r'"fill_values"\s*:\s*\[([\s\S]*?)\]', clean)
    if fills_m:
        strs = re.findall(r'"((?:[^"\\]|\\.)*)"', fills_m.group(1))
        fallback["fill_values"] = [s.replace('\\"', '"') for s in strs]
    else:
        fallback["fill_values"] = []

    if (
        "answer" in fallback
        or fallback.get("selected_option_ids")
        or fallback.get("selected_option_texts")
        or fallback.get("fill_values")
    ):
        return fallback
    return None


def _strip_surrounding_code_fence(val: str) -> str:
    txt = str(val).replace("\r\n", "\n")
    m = re.match(r"^```(?:[a-zA-Z0-9_+-]+)?\s*\n([\s\S]*?)\n?```\s*$", txt.strip())
    if m:
        return m.group(1)
    return txt


def _resolve_ordered_fill_values(
    parsed: dict[str, Any],
    widgets: list[Any] | None = None,
) -> list[str]:
    """Extract ordered blank strings from `fill_values` list or named `blanks` map."""
    raw_list = parsed.get("fill_values")
    if isinstance(raw_list, list) and raw_list:
        return [str(v) for v in raw_list]

    raw_map = parsed.get("blanks")
    if isinstance(raw_map, dict) and raw_map and widgets:
        ordered: list[str] = []
        norm_map = {str(k).strip().lower(): str(v) for k, v in raw_map.items()}
        for idx, w in enumerate(widgets):
            w_id = str(getattr(w, "widget_id", idx) if not isinstance(w, dict) else w.get("id", idx))
            w_name = str(getattr(w, "name", "") if not isinstance(w, dict) else w.get("name", "")).strip().lower()
            w_dom = str(getattr(w, "dom_id", "") if not isinstance(w, dict) else w.get("domId", "")).strip().lower()
            w_ph = str(getattr(w, "placeholder", "") if not isinstance(w, dict) else w.get("placeholder", "")).strip().lower()
            candidates = [f"blank_{w_id}", w_id, w_name, w_dom, w_ph]
            val = ""
            for key in candidates:
                if key and key in norm_map:
                    val = norm_map[key]
                    break
            if val:
                ordered.append(val)
        if len(ordered) == len(widgets):
            return ordered

    if isinstance(raw_map, list) and raw_map:
        return [str(v) for v in raw_map]

    # Single-blank scalar `answer` fallback ONLY when there is strictly 1 blank widget
    if widgets is not None and len(widgets) == 1 and parsed.get("answer") is not None:
        ans = str(parsed.get("answer"))
        if ans.strip():
            return [ans]
    return []


def _extract_free_text_answer(parsed: dict[str, Any]) -> str:
    """Extract scalar answer string from `answer` (or `fill_values[0]` fallback) cleanly."""
    if "answer" in parsed and parsed["answer"] is not None:
        raw = parsed["answer"]
        if isinstance(raw, (list, dict)):
            return json.dumps(raw)
        return _strip_surrounding_code_fence(str(raw)).strip("\r\n")
    fv = parsed.get("fill_values")
    if isinstance(fv, list) and fv and str(fv[0]).strip():
        return _strip_surrounding_code_fence(str(fv[0])).strip("\r\n")
    return ""


def validate_typed_response_payload(
    parsed: dict[str, Any] | None,
    *,
    expected_type: str,
    num_options: int,
    has_widgets: bool = False,
    is_multi: bool = False,
    widgets: list[Any] | None = None,
) -> tuple[bool, dict[str, Any], str]:
    """Validate structured AI JSON strictly against the classified question type."""
    if not isinstance(parsed, dict):
        return False, {}, "AI response is not a valid JSON object."

    q_type = str(parsed.get("question_type") or parsed.get("type") or expected_type or "").strip()
    reasoning = str(parsed.get("reasoning_summary") or parsed.get("reasoning") or "").strip()
    ambiguity = bool(parsed.get("ambiguity_detected", False))
    manual_review = bool(parsed.get("needs_manual_review", False))

    raw_conf = parsed.get("confidence", 1.0)
    try:
        confidence = max(0.0, min(1.0, float(raw_conf)))
    except Exception:
        confidence = 0.0

    # Option-selecting questions (SINGLE_CHOICE, MULTIPLE_CHOICE, TRUE_FALSE/CODE_OUTPUT/NUMERICAL with options)
    if num_options > 0:
        sel_ids_raw = parsed.get("selected_option_ids")
        sel_texts = [str(t) for t in (parsed.get("selected_option_texts") or [])]
        if not isinstance(sel_ids_raw, list) or not sel_ids_raw:
            return False, {}, "Model returned empty selected_option_ids."

        valid_ids: list[int] = []
        for item in sel_ids_raw:
            if isinstance(item, bool):
                return False, {}, f"Invalid boolean option ID: {item!r}"
            try:
                oid = int(item)
            except Exception:
                return False, {}, f"Invalid non-integer option ID: {item!r}"
            if oid < 0 or oid >= num_options:
                return False, {}, f"Option ID {oid} out of range [0, {num_options - 1}]."
            if oid not in valid_ids:
                valid_ids.append(oid)

        if not is_multi and len(valid_ids) > 1:
            return False, {}, f"Single-select question received multiple option IDs: {valid_ids}."

        return True, {
            "question_type": q_type or expected_type or ("MULTIPLE_CHOICE" if is_multi else "SINGLE_CHOICE"),
            "selected_option_ids": valid_ids,
            "selected_option_texts": sel_texts,
            "fill_values": [],
            "answer": str(parsed.get("answer") or ""),
            "reasoning_summary": reasoning,
            "confidence": confidence,
            "ambiguity_detected": ambiguity,
            "needs_manual_review": manual_review,
        }, ""

    # Actual Fill-in-the-Blank questions
    if expected_type.upper() == "FILL_IN_THE_BLANK":
        fill_values = _resolve_ordered_fill_values(parsed, widgets=widgets)
        if not fill_values or any(not str(v).strip() for v in fill_values):
            return False, {}, "Fill-in-the-blank response returned empty or incomplete fill_values."
        if widgets and len(fill_values) != len(widgets):
            return False, {}, f"Expected {len(widgets)} blank value(s), got {len(fill_values)}."
        return True, {
            "question_type": q_type or "FILL_IN_THE_BLANK",
            "selected_option_ids": [],
            "selected_option_texts": [],
            "fill_values": fill_values,
            "answer": fill_values[0] if len(fill_values) == 1 else "",
            "reasoning_summary": reasoning,
            "confidence": confidence,
            "ambiguity_detected": ambiguity,
            "needs_manual_review": manual_review,
        }, ""

    # Free-text / Code-Output / Code-Trace / Output-Prediction / Numerical / Math / True-False input widget questions
    if has_widgets:
        ans = _extract_free_text_answer(parsed)
        if not ans or not ans.strip():
            return False, {}, f"{expected_type} response returned empty answer."
        if expected_type.upper() == "TRUE_FALSE":
            low = ans.strip().lower()
            if low in ("true", "t"):
                ans = "True"
            elif low in ("false", "f"):
                ans = "False"
            else:
                return False, {}, f"TRUE_FALSE question expected 'True' or 'False', got {ans!r}."
        if expected_type.upper() == "NUMERICAL":
            if len(ans.strip()) > 60 and not re.search(r"[+-]?\d", ans):
                return False, {}, f"NUMERICAL question received non-numeric prose: {ans[:60]!r}."
        return True, {
            "question_type": q_type or expected_type or "CODE_OUTPUT",
            "selected_option_ids": [],
            "selected_option_texts": [],
            "fill_values": [ans],
            "answer": ans,
            "reasoning_summary": reasoning,
            "confidence": confidence,
            "ambiguity_detected": ambiguity,
            "needs_manual_review": manual_review,
        }, ""

    return False, {}, "No options or answer input widgets detected."


def validate_mcq_response_payload(
    parsed: dict[str, Any] | None,
    num_options: int,
    has_blanks: bool = False,
    is_multi: bool = False,
) -> tuple[bool, dict[str, Any], str]:
    """Backward-compatible wrapper validating MCQ or blank JSON payloads."""
    expected = "FILL_IN_THE_BLANK" if (has_blanks and num_options == 0) else ("MULTIPLE_CHOICE" if is_multi else "SINGLE_CHOICE")
    return validate_typed_response_payload(
        parsed,
        expected_type=expected,
        num_options=num_options,
        has_widgets=has_blanks,
        is_multi=is_multi,
    )


def clean_code_block(text: str | None) -> str:
    """Reconstructed `bot.py:271` — strips surrounding markdown code fences."""
    if not text:
        return ""
    c = text.strip()
    c = re.sub(r"^```[a-zA-Z0-9_+-]*\s*\n?", "", c)
    c = re.sub(r"\n?```\s*$", "", c)
    return c.strip()


def parse_ai_coding_response(raw_text: str | None) -> dict[str, str] | None:
    """Reconstructed `bot.py:279` — extracts HTML/CSS/JS or single-editor code blocks."""
    if not raw_text:
        return None

    res: dict[str, str] = {
        "html": "",
        "css": "",
        "javascript": "",
        "single_code": "",
    }

    html_m = re.search(r"<HTML_CODE>([\s\S]*?)</HTML_CODE>", raw_text, re.IGNORECASE)
    css_m = re.search(r"<CSS_CODE>([\s\S]*?)</CSS_CODE>", raw_text, re.IGNORECASE)
    js_m = re.search(r"<JS_CODE>([\s\S]*?)</JS_CODE>", raw_text, re.IGNORECASE)
    single_m = re.search(r"<SINGLE_CODE>([\s\S]*?)</SINGLE_CODE>", raw_text, re.IGNORECASE)

    if html_m:
        res["html"] = clean_code_block(html_m.group(1))
    if css_m:
        res["css"] = clean_code_block(css_m.group(1))
    if js_m:
        res["javascript"] = clean_code_block(js_m.group(1))
    if single_m:
        res["single_code"] = clean_code_block(single_m.group(1))

    if any(res.values()):
        return res

    j = parse_ai_json(raw_text)
    if isinstance(j, dict) and any(j.get(k) for k in ("html", "css", "javascript", "single_code")):
        res["html"] = clean_code_block(str(j.get("html", "")))
        res["css"] = clean_code_block(str(j.get("css", "")))
        res["javascript"] = clean_code_block(str(j.get("javascript", "")))
        res["single_code"] = clean_code_block(str(j.get("single_code", "")))
        if any(res.values()):
            return res

    blocks = re.findall(r"```([a-zA-Z0-9_+-]*)\s*\n([\s\S]*?)```", raw_text)
    for lang, code in blocks:
        l_low = lang.strip().lower()
        c_clean = code.strip()
        if l_low == "html":
            res["html"] = c_clean
        elif l_low == "css":
            res["css"] = c_clean
        elif l_low in ("javascript", "js"):
            res["javascript"] = c_clean
        else:
            if not res["single_code"]:
                res["single_code"] = c_clean

    if any(res.values()):
        return res

    if len(raw_text.strip()) > 5:
        res["single_code"] = clean_code_block(raw_text)
        return res

    return None
