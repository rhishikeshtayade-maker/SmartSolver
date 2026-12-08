"""MCQ and fill-in-the-blank DOM extraction and interaction helpers.

Reconstructed from `bot.pyc` (`L510-858`):
`extract_mcq_and_blanks`, `normalize_for_match`, `fix_option_ids`, `find_ids_by_text`,
`is_option_selected`, `get_option_center`, `click_option_by_id`, `fill_input_blanks`,
`click_submit_or_next`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import html
import json
import re
import time
from typing import Any, Callable


@dataclass(frozen=True)
class CanonicalOption:
    """Canonical representation of an extracted MCQ option preserved across the pipeline."""

    option_id: int
    dom_index: int
    label: str
    exact_text: str
    normalized_text: str
    input_type: str = "unknown"
    visible: bool = True
    selected: bool = False
    rect: dict[str, float] = field(default_factory=dict)


_EXTRACT_MCQ_JS = """() => {
    document.querySelectorAll('[data-bot-opt-id]').forEach(el => el.removeAttribute('data-bot-opt-id'));
    document.querySelectorAll('[data-bot-blank-id]').forEach(el => el.removeAttribute('data-bot-blank-id'));
    let codeSnippets = [];
    let codeSources = [];
    let editorLeftBoundary = window.innerWidth;
    const rawVisibleText = (document.body ? (document.body.innerText || '') : '').toLowerCase();
    const editorReferenced = /\\b(ace editor|code editor|in the editor|from the editor|editor below|editor above)\\b/.test(rawVisibleText);

    // 1) Extract <pre> and standalone <code> blocks in question area FIRST, preserving indentation
    document.querySelectorAll('pre, code').forEach(b => {
        if (b.closest('.ace_editor, .monaco-editor, .cm-editor, nav, header, footer')) return;
        if (b.tagName === 'CODE' && b.closest('pre')) return;
        const r = b.getBoundingClientRect();
        if (r.width > 0 && r.height > 0 && r.left < editorLeftBoundary) {
            const t = (b.innerText || b.textContent || "").replace(/^\\s*\\n+|\\n+\\s*$/g, '');
            if (t.trim().length > 2 && !codeSnippets.includes(t)) {
                codeSnippets.push(t);
                codeSources.push({ source: 'pre_code', code: t });
            }
        }
    });

    // 2) Inspect editors cleanly — never mistake boilerplate or unrelated split-pane editors when question code already exists
    const editorBoilerplateRe = /^\\s*(?:#|\\/\\/)?\\s*(write your code|start typing|enter your code|type here)\\b/i;
    document.querySelectorAll('.ace_editor, .monaco-editor, .cm-editor').forEach(ed => {
        const r = ed.getBoundingClientRect();
        if (r.width > 50 && r.height > 40) {
            if (r.left > 240 && r.left < editorLeftBoundary) { editorLeftBoundary = r.left; }
            let val = "";
            let srcKind = ed.classList.contains('ace_editor') ? 'ace_editor' : (ed.classList.contains('monaco-editor') ? 'monaco_editor' : 'cm_editor');
            try {
                const aceInst = (ed.env && ed.env.editor) || (window.ace && window.ace.edit(ed));
                if (aceInst && typeof aceInst.getValue === 'function') val = aceInst.getValue();
            } catch (e) {}
            if (!val) { val = Array.from(ed.querySelectorAll('.ace_line, .view-line, .cm-line')).map(l => l.innerText).join('\\n'); }
            const cleaned = (val || '').replace(/^\\s*\\n+|\\n+\\s*$/g, '');
            const isBoilerplate = !cleaned.trim() || editorBoilerplateRe.test(cleaned);
            const isReadOnly = ed.getAttribute('aria-readonly') === 'true' || ed.classList.contains('ace_read-only');
            const shouldIncludeEditor = !isBoilerplate && (editorReferenced || isReadOnly || codeSnippets.length === 0);
            if (shouldIncludeEditor && !codeSnippets.includes(cleaned)) {
                codeSnippets.push(cleaned);
                codeSources.push({ source: srcKind, code: cleaned });
            }
        }
    });
    const tablesList = [];
    document.querySelectorAll('table').forEach(tbl => {
        if (tbl.closest('nav, header, footer, [role="navigation"]')) return;
        const r = tbl.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) return;
        const rows = Array.from(tbl.querySelectorAll('tr')).map(tr =>
            Array.from(tr.querySelectorAll('th, td')).map(c => (c.innerText || '').trim().replace(/\\s+/g, ' ')).join(' | ')
        ).filter(Boolean);
        if (rows.length > 0) tablesList.push(rows.join('\\n'));
    });
    const blankInputs = [];
    const allInputs = Array.from(document.querySelectorAll('input[type="text"], input[type="number"], input:not([type]), textarea, [contenteditable="true"]'));
    for (const inp of allInputs) {
        if (inp.closest('.ace_editor, .monaco-editor, .CodeMirror, .cm-editor, nav, header, footer')) continue;
        const p = (inp.placeholder || "").toLowerCase();
        if (p.includes("search") || p.includes("filter")) continue;
        const r = inp.getBoundingClientRect();
        if (r.width > 20 && r.height > 12 && r.top > 50 && r.left < editorLeftBoundary - 10) {
            const bid = blankInputs.length;
            inp.setAttribute('data-bot-blank-id', String(bid));
            const tag = (inp.tagName || "INPUT").toLowerCase();
            const inQuestionContainer = !!(
                inp.closest('p, pre, code, li, blockquote, label, h1, h2, h3, h4, span')
                && ((inp.closest('p, pre, code, li, blockquote, label, h1, h2, h3, h4') || {}).innerText || '').trim().length > 0
            );
            blankInputs.push({
                id: bid,
                tagName: inp.isContentEditable ? "contenteditable" : tag,
                inputType: tag === "textarea" ? "textarea" : (inp.type || "text").toLowerCase(),
                name: inp.name || "",
                domId: inp.id || "",
                ariaLabel: inp.getAttribute('aria-label') || "",
                placeholder: inp.placeholder || "",
                value: inp.isContentEditable ? (inp.innerText || "") : (inp.value || ""),
                inQuestionContainer: inQuestionContainer,
            });
        }
    }
    const stripChrome = (root) => {
        root.querySelectorAll(
            '.ace_editor, .monaco-editor, .cm-editor, nav, header, footer, script, style, noscript, iframe, ' +
            '[role="navigation"], [class*="Sidebar"], [class*="sidebar"], [class*="ProfileContainer"], ' +
            '[class*="profileContainer"], [class*="Timer"], [class*="Breadcrumb"]'
        ).forEach(e => e.remove());
    };
    const stripDuplicateMathInClone = (root) => {
        if (!root) return;
        // Prefer accessible MathML/LaTeX annotations over duplicated visual KaTeX/MathJax rendering
        root.querySelectorAll('.katex').forEach(k => {
            const ann = k.querySelector('.katex-mathml annotation[encoding="application/x-tex"], annotation');
            const mml = k.querySelector('.katex-mathml');
            const htmlPart = k.querySelector('.katex-html');
            if (ann && (ann.textContent || '').trim()) {
                let tex = (ann.textContent || '').trim()
                    .replace(/\\\\bmod\\b|\\\\mod\\b/g, ' mod ')
                    .replace(/\\\\times\\b/g, ' * ')
                    .replace(/\\\\div\\b/g, ' / ')
                    .replace(/\\\\cdot\\b/g, ' * ');
                k.replaceWith(document.createTextNode(tex));
            } else if (mml && htmlPart) {
                htmlPart.remove();
            }
        });
        root.querySelectorAll('mjx-container').forEach(mjx => {
            const assist = mjx.querySelector('mjx-assistive-mml');
            const vis = mjx.querySelector('mjx-math');
            if (assist && vis) {
                vis.remove();
            }
        });
        // Preserve superscripts/subscripts & MathML fractions without flattening signs
        root.querySelectorAll('sup, msup').forEach(el => {
            if (el.tagName && el.tagName.toLowerCase() === 'sup') {
                const t = (el.textContent || '').trim();
                if (t) el.replaceWith(document.createTextNode('^' + t));
            }
        });
        root.querySelectorAll('sub').forEach(el => {
            const t = (el.textContent || '').trim();
            if (t) el.replaceWith(document.createTextNode('_' + t));
        });
        root.querySelectorAll('mfrac').forEach(frac => {
            const kids = Array.from(frac.children);
            if (kids.length >= 2) {
                const num = (kids[0].textContent || '').trim();
                const den = (kids[1].textContent || '').trim();
                frac.replaceWith(document.createTextNode(`(${num})/(${den})`));
            }
        });
    };
    const extractAccessibleText = (el) => {
        if (!el) return '';
        const cl = el.cloneNode(true);
        stripDuplicateMathInClone(cl);
        return (cl.innerText || cl.textContent || '').trim();
    };
    const explicitBlankPlaceholderMatches = ((document.body ? (document.body.innerText || '') : '').match(/(___{2,}|\\[blank\\]|<blank>|\\(blank\\))/gi) || []).length;
    const buildClone = () => {
        const clone = document.body.cloneNode(true);
        stripChrome(clone);
        stripDuplicateMathInClone(clone);
        if (blankInputs.length > 0) {
            clone.querySelectorAll('[data-bot-blank-id]').forEach(cb => {
                const bid = parseInt(cb.getAttribute('data-bot-blank-id') || '0', 10);
                const meta = blankInputs[bid] || {};
                // Only inject blank markers when input is inline or non-textarea blank; keep standalone textareas distinct
                const isStandaloneTextarea = (meta.tagName === 'textarea' && !meta.inQuestionContainer && blankInputs.length === 1);
                if (isStandaloneTextarea) {
                    cb.parentNode.replaceChild(document.createTextNode(' '), cb);
                } else {
                    const marker = document.createTextNode(` [___BLANK_${bid}___] `);
                    cb.parentNode.replaceChild(marker, cb);
                }
            });
        }
        return clone;
    };
    const qClone = buildClone();
    const paragraphs = [];
    const headings = [];
    qClone.querySelectorAll('h1, h2, h3, h4, p, li, blockquote').forEach(el => {
        if (el.closest('[data-bot-opt-id], table')) return;
        const t = (el.innerText || "").trim();
        if (!t) return;
        if (/^H[1-4]$/.test(el.tagName)) {
            if (!headings.includes(t)) headings.push(t);
        }
        if (!paragraphs.includes(t)) paragraphs.push(t);
    });
    const questionTextWithBlanks = (qClone.innerText || "").trim();
    const ignoredTexts = new Set(["submit","run","next","previous","prev","back","skip","save","finish","end test","clear","reset","hint","solution","submit answer","check","verify","continue","retry","try again","full screen","exit full screen","copy","reset code","ai tutor"]);
    let submitTop = Math.max(window.innerHeight, document.documentElement.scrollHeight || window.innerHeight);
    document.querySelectorAll('button, [role="button"]').forEach(b => {
        const r = b.getBoundingClientRect();
        const t = (b.innerText || "").trim().toLowerCase();
        if (r.width > 30 && r.height > 20 && r.left < editorLeftBoundary && (t === "submit" || t === "submit answer" || t === "save & next")) {
            if (r.top > 150 && r.top < submitTop) submitTop = r.top + 20;
        }
    });
    let optionCandidates = [];
    let isMultiSelectHint = false;
    const isVisibleOption = (el) => {
        if (!el) return false;
        if (el.hasAttribute('hidden') || el.getAttribute('aria-hidden') === 'true') return false;
        const style = window.getComputedStyle(el);
        if (!style || style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') === 0) return false;
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
    };
    const potentialParents = Array.from(document.querySelectorAll('ul, ol, div, section, form'));
    let bestSiblingGroup = [];
    for (const parent of potentialParents) {
        if (parent.closest('.ace_editor, .monaco-editor, .cm-editor, nav, header, footer')) continue;
        if (!isVisibleOption(parent)) continue;
        const pr = parent.getBoundingClientRect();
        if (pr.width < 100 || pr.left >= editorLeftBoundary - 15 || pr.top < 60) continue;
        const children = Array.from(parent.children).filter(c => {
            if (!isVisibleOption(c)) return false;
            const cr = c.getBoundingClientRect();
            const ct = (c.innerText || "").trim();
            return cr.width > 80 && cr.height >= 24 && cr.height < 600 && cr.top > 80 && cr.top < submitTop + 120 && cr.left < editorLeftBoundary - 15 && ct.length >= 1 && ct.length < 4000 && !ignoredTexts.has(ct.toLowerCase());
        });
        if (children.length >= 2 && children.length <= 8) {
            const firstRect = children[0].getBoundingClientRect();
            const allAligned = children.every((c, idx) => {
                const r = c.getBoundingClientRect();
                const sameLeft = Math.abs(r.left - firstRect.left) <= 20;
                const sameWidth = Math.abs(r.width - firstRect.width) <= 40;
                const stackedVertically = idx === 0 || r.top >= children[idx - 1].getBoundingClientRect().top + 12;
                return sameLeft && sameWidth && stackedVertically;
            });
            if (allAligned && children.length >= bestSiblingGroup.length) { bestSiblingGroup = children; }
        }
    }
    const splitLabelAndText = (rawText) => {
        const m = rawText.match(/^(Option\\s+[A-Fa-f1-6][.:]?|\\([A-Fa-f1-6]\\)|[A-Fa-f][.)])\\s+([\\s\\S]*)$/i);
        if (m && m[2] && m[2].trim().length > 0) {
            return { label: m[1].trim(), text: m[2].trim() };
        }
        return { label: "", text: rawText.trim() };
    };
    const isOptSelected = (el) => {
        if (el.getAttribute('aria-checked') === 'true' || el.getAttribute('data-selected') === 'true') return true;
        const inp = el.querySelector('input[type="radio"], input[type="checkbox"]');
        return !!(inp && inp.checked);
    };
    const detectOptInputType = (el) => {
        if (el.matches('input[type="checkbox"], [role="checkbox"]') || el.querySelector('input[type="checkbox"], [role="checkbox"]')) return "checkbox";
        if (el.matches('input[type="radio"], [role="radio"]') || el.querySelector('input[type="radio"], [role="radio"]')) return "radio";
        return "unknown";
    };
    if (bestSiblingGroup.length >= 2) {
        bestSiblingGroup.forEach((el, domIdx) => {
            const rect = el.getBoundingClientRect();
            const rawText = extractAccessibleText(el);
            const parsed = splitLabelAndText(rawText);
            const inputType = detectOptInputType(el);
            if (inputType === "checkbox") { isMultiSelectHint = true; }
            optionCandidates.push({ el: el, domIndex: domIdx, label: parsed.label, text: parsed.text, rawText: rawText, inputType: inputType, visible: true, selected: isOptSelected(el), rect: { left: rect.left, top: rect.top, width: rect.width, height: rect.height } });
        });
    }
    if (optionCandidates.length < 2) {
        const clickables = Array.from(document.querySelectorAll('[role="radio"], [role="checkbox"], input[type="radio"], input[type="checkbox"], li, [class*="option"], [class*="Option"], [class*="choice"], [class*="Choice"], button, label'));
        clickables.forEach((el, domIdx) => {
            if (el.closest('.ace_editor, .monaco-editor, .cm-editor, nav, header, footer')) return;
            if (!isVisibleOption(el)) return;
            const rect = el.getBoundingClientRect();
            if (rect.width < 60 || rect.height < 22 || rect.height > 600) return;
            if (rect.top < 80 || rect.top > submitTop + 120 || rect.left >= editorLeftBoundary - 15) return;
            const childOpts = el.querySelectorAll('li, button, [class*="option"], [class*="Option"]');
            if (childOpts.length >= 2) return;
            const rawText = extractAccessibleText(el);
            if (!rawText || rawText.length > 4000 || ignoredTexts.has(rawText.toLowerCase())) return;
            const sameSpot = optionCandidates.some(existing => Math.abs(existing.rect.top - rect.top) < 12);
            if (!sameSpot) {
                const parsed = splitLabelAndText(rawText);
                const inputType = detectOptInputType(el);
                if (inputType === "checkbox") { isMultiSelectHint = true; }
                optionCandidates.push({ el: el, domIndex: domIdx, label: parsed.label, text: parsed.text, rawText: rawText, inputType: inputType, visible: true, selected: isOptSelected(el), rect: { left: rect.left, top: rect.top, width: rect.width, height: rect.height } });
            }
        });
    }
    optionCandidates.sort((a, b) => a.rect.top - b.rect.top);
    const finalOptions = optionCandidates.map((item, idx) => {
        item.el.setAttribute('data-bot-opt-id', String(idx));
        return { id: idx, domIndex: item.domIndex, label: item.label, text: item.text, rawText: item.rawText, inputType: item.inputType || "unknown", visible: item.visible, selected: item.selected, rect: item.rect };
    });
    const lowerQ = questionTextWithBlanks.toLowerCase();
    if (lowerQ.includes("select all") || lowerQ.includes("multiple") || lowerQ.includes("more than one") || lowerQ.includes("which of the following are") || lowerQ.includes("choose all")) { isMultiSelectHint = true; }
    const hasQuestionImage = Array.from(document.querySelectorAll('img, svg')).some(img => {
        if (img.closest('nav, header, footer, .ace_editor, .monaco-editor')) return false;
        const r = img.getBoundingClientRect();
        return r.width > 90 && r.height > 60 && r.left < editorLeftBoundary;
    });
    return {
        questionText: questionTextWithBlanks,
        rawQuestionLength: questionTextWithBlanks.length,
        headings: headings,
        paragraphs: paragraphs,
        codeText: codeSnippets.join("\\n\\n"),
        codeBlocks: codeSnippets,
        codeSources: codeSources,
        editorReferenced: editorReferenced,
        tablesText: tablesList.join("\\n\\n"),
        tables: tablesList,
        options: finalOptions,
        blanks: blankInputs,
        answerWidgets: blankInputs,
        explicitBlankPlaceholderCount: explicitBlankPlaceholderMatches,
        isMultiSelectHint: isMultiSelectHint,
        selectionMode: isMultiSelectHint ? "multiple" : "single",
        hasQuestionImage: hasQuestionImage,
        extractionComplete: questionTextWithBlanks.length > 0 && (finalOptions.length > 0 || blankInputs.length > 0),
        truncated: false,
    };
}"""

_FILL_BLANKS_JS = """([i, v]) => {
    const inp = document.querySelector(`[data-bot-blank-id="${i}"]`);
    if (!inp) return;
    inp.focus();
    if (inp.isContentEditable) {
        inp.innerText = v;
        inp.dispatchEvent(new Event('input', { bubbles: true }));
        inp.dispatchEvent(new Event('change', { bubbles: true }));
    } else {
        const proto = inp.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
        const nativeSetter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
        if (nativeSetter) { nativeSetter.call(inp, v); } else { inp.value = v; }
        inp.dispatchEvent(new Event('input', { bubbles: true }));
        inp.dispatchEvent(new Event('change', { bubbles: true }));
        inp.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true, key: 'Enter' }));
    }
    inp.blur();
}"""

_CLICK_SUBMIT_OR_NEXT_JS = """(act) => {
    const buttons = Array.from(document.querySelectorAll('button, [role="button"], input[type="submit"]'));
    const submitWords = ["submit", "submit answer", "save & next", "check", "verify", "confirm"];
    const nextWords = ["next", "next question", "continue", "proceed", ">"];
    const excludedWords = ["end practice", "end test", "finish test", "quit", "exit", "cancel", "logout", "sign out", "reset", "clear", "skip", "previous", "prev", "back", "helpful"];
    const targetList = act === "submit" ? submitWords : nextWords;
    for (const w of targetList) {
        for (const b of buttons) {
            const cls = (typeof b.className === 'string' ? b.className : '').toLowerCase();
            if (b.disabled || b.getAttribute('aria-disabled') === 'true' || cls.includes('disabled')) continue;
            const style = window.getComputedStyle(b);
            if (style.visibility === 'hidden' || style.display === 'none') continue;
            const r = b.getBoundingClientRect();
            if (r.width === 0 || r.height === 0) continue;
            const rawLabel = (b.innerText || b.value || b.getAttribute('aria-label') || b.getAttribute('title') || "").trim().toLowerCase().replace(/\\s+/g, ' ');
            if (!rawLabel || excludedWords.some(ex => rawLabel.includes(ex))) continue;
            if (rawLabel === w || rawLabel.startsWith(w + " ")) {
                b.scrollIntoView({block:'center'});
                b.click();
                return rawLabel;
            }
        }
    }
    return null;
}"""

_INSPECT_CONTROL_STATE_JS = """() => {
    const buttons = Array.from(document.querySelectorAll('button, [role="button"], input[type="submit"]'));
    const submitWords = ["submit", "submit answer", "save & next", "check", "verify", "confirm"];
    const nextWords = ["next", "next question", "continue", "proceed", ">"];
    const excludedWords = ["end practice", "end test", "finish test", "quit", "exit", "cancel", "logout", "sign out", "reset", "clear", "skip", "previous", "prev", "back", "helpful"];

    let submitPresent = false;
    let submitEnabled = false;
    let submitLabel = "";
    let hasNext = false;
    let nextLabel = "";

    for (const b of buttons) {
        const style = window.getComputedStyle(b);
        if (style.visibility === 'hidden' || style.display === 'none') continue;
        const r = b.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        const rawLabel = (b.innerText || b.value || b.getAttribute('aria-label') || b.getAttribute('title') || "").trim().toLowerCase().replace(/\\s+/g, ' ');
        if (!rawLabel || excludedWords.some(ex => rawLabel.includes(ex))) continue;
        const cls = (typeof b.className === 'string' ? b.className : '').toLowerCase();
        const isEnabled = !b.disabled && b.getAttribute('aria-disabled') !== 'true' && !cls.includes('disabled');

        if (submitWords.some(w => rawLabel === w || rawLabel.startsWith(w + " "))) {
            submitPresent = true;
            if (isEnabled) {
                submitEnabled = true;
                submitLabel = rawLabel;
            } else if (!submitLabel) {
                submitLabel = rawLabel;
            }
        }
        if (nextWords.some(w => rawLabel === w || rawLabel.startsWith(w + " ")) && isEnabled) {
            hasNext = true;
            nextLabel = rawLabel;
        }
    }
    return {
        supported: true,
        submitPresent,
        submitEnabled,
        submitLabel,
        hasNext,
        nextLabel,
    };
}"""


def extract_mcq_and_blanks(tab: Any) -> dict[str, Any]:
    """Reconstructed `bot.py:510` — extracts question text, code, options, and blanks."""
    return tab.evaluate(_EXTRACT_MCQ_JS)


_SUPERSCRIPT_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ", "0123456789+-=()ni")
_SUBSCRIPT_MAP = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎", "0123456789+-=()")


def collapse_math_duplicates(text: str) -> str:
    """Collapse exact adjacent repeated KaTeX/MathJax visual+accessible token runs (e.g. '7 - 1 mod 26 7 - 1 mod 26')."""
    tokens = text.split()
    n = len(tokens)
    if n < 4:
        return text
    # Check whole-string duplication
    if n % 2 == 0 and tokens[: n // 2] == tokens[n // 2 :]:
        return " ".join(tokens[: n // 2])
    # Check trailing repeated phrase (e.g., "Multiply ciphertext by 7 - 1 mod 26 7 - 1 mod 26")
    for half_len in range(n // 2, 1, -1):
        start = n - 2 * half_len
        if start >= 0 and tokens[start : start + half_len] == tokens[start + half_len :]:
            return " ".join(tokens[: start + half_len])
    return text


def normalize_math_expression(s: str) -> str:
    """Normalize mathematical symbols, Unicode super/subscripts, line breaks, and duplicated math spans
    while strictly preserving mathematical distinctions (-1 vs +1, exponents, *, /, mod)."""
    text = html.unescape(str(s)).replace("\u00a0", " ")
    # Normalize Unicode math operators safely
    text = text.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    text = text.replace("\u00d7", "*").replace("\u00b7", "*").replace("\u22c5", "*")
    text = text.replace("\u00f7", "/")
    text = text.replace("\u2264", "<=").replace("\u2265", ">=").replace("\u2260", "!=").replace("\u2261", "==")
    # LaTeX inline helpers
    text = re.sub(r"\\(?:bmod|pmod|mod)\b", " mod ", text, flags=re.IGNORECASE)
    text = re.sub(r"\\times\b", "*", text)
    text = re.sub(r"\\cdot\b", "*", text)
    text = re.sub(r"\\div\b", "/", text)
    text = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r"(\1)/(\2)", text)
    # Convert contiguous Unicode superscript/subscript runs to ASCII ^... and _...
    text = re.sub(r"([⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ]+)", lambda m: "^" + m.group(1).translate(_SUPERSCRIPT_MAP), text)
    text = re.sub(r"([₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎]+)", lambda m: "_" + m.group(1).translate(_SUBSCRIPT_MAP), text)
    # Unwrap simple ^{...} / _{...} braces
    text = re.sub(r"\^\{([^{}]+)\}", r"^\1", text)
    text = re.sub(r"_\{([^{}]+)\}", r"_\1", text)
    text = text.strip().lower()
    # Strip option label prefixes only when followed by whitespace so math fractions like (a)/(b) or 1.5 are preserved
    text = re.sub(r"^(?:option\s+[a-f1-6][.:]?|\([a-f1-6]\)|[a-f1-6][\.\)])\s+", "", text)
    text = re.sub(r"[`'\"“”‘’]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    # Rejoin spaces around ^ and _ introduced by line-broken KaTeX (e.g. "7 ^ - 1" -> "7^-1")
    text = re.sub(r"\s*\^\s*([+\-])\s*(\d+)", r"^\1\2", text)
    text = re.sub(r"\s*\^\s*([a-z0-9()]+)", r"^\1", text)
    text = re.sub(r"\s*_\s*([+\-]?\w+)", r"_\1", text)
    text = collapse_math_duplicates(text)
    return text.strip()


def math_comparison_variants(s: str) -> tuple[str, str]:
    """Return `(strict_math_norm, visual_caret_flat)` preserving signs, exponents, and operators."""
    strict = normalize_math_expression(s)
    # Visual KaTeX flattens `7^-1` into `7\n-\n1` (dropping `^` while keeping `-1` intact!).
    # Remove `^` only before a signed exponent/digit and tighten `7 - 1` -> `7-1` for secondary comparison.
    flat = re.sub(r"\s*\^\s*", "", strict)
    flat = re.sub(r"(?<=[a-z0-9)])\s*([+\-])\s*(?=[a-z0-9(])", r"\1", flat)
    return strict, flat


def normalize_for_match(s: str) -> str:
    """Reconstructed `bot.py:643` — normalizes option strings including math without stripping code tokens."""
    return normalize_math_expression(s)


def canonicalize_options(raw_options: list[dict[str, Any]]) -> list[CanonicalOption]:
    """Build canonical, index-stable `CanonicalOption` objects from extracted DOM options."""
    result: list[CanonicalOption] = []
    for pos, raw in enumerate(raw_options):
        if raw.get("visible") is False:
            continue
        oid = int(raw.get("id", pos))
        dom_index = int(raw.get("domIndex", pos))
        exact_text = str(raw.get("rawText") or raw.get("text") or "").strip()
        clean_text = str(raw.get("text") or exact_text).strip()
        label = str(raw.get("label") or "").strip()
        norm = normalize_for_match(clean_text or exact_text)
        result.append(
            CanonicalOption(
                option_id=oid,
                dom_index=dom_index,
                label=label,
                exact_text=exact_text,
                normalized_text=norm,
                input_type=str(raw.get("inputType") or "unknown"),
                visible=bool(raw.get("visible", True)),
                selected=bool(raw.get("selected", False)),
                rect=dict(raw.get("rect") or {}),
            )
        )
    return result


def fix_option_ids(sel_ids: list[Any], n: int) -> list[int]:
    """Reconstructed `bot.py:652` — normalizes 1-based IDs to 0-based when out of range."""
    ids: list[int] = []
    for x in sel_ids:
        try:
            ids.append(int(x))
        except Exception:
            continue
    if not ids or n <= 0:
        return []
    if any(i >= n for i in ids) and min(ids) >= 1 and max(ids) <= n:
        return [i - 1 for i in ids]
    return [i for i in ids if 0 <= i < n]


def validate_option_ids(sel_ids: list[Any], n: int) -> tuple[list[int], str]:
    """Strictly validate 0-based integer option IDs without inventing or shifting."""
    if n <= 0:
        return [], "No options available."
    if not isinstance(sel_ids, list) or not sel_ids:
        return [], "Model returned empty selected_option_ids."
    valid: list[int] = []
    for x in sel_ids:
        if isinstance(x, bool):
            return [], f"Invalid boolean option ID: {x}"
        try:
            idx = int(x)
        except Exception:
            return [], f"Non-integer option ID: {x!r}"
        if idx < 0 or idx >= n:
            return [], f"Option ID {idx} out of range [0, {n - 1}]."
        if idx not in valid:
            valid.append(idx)
    return valid, ""


def find_exact_id_candidates(text: str, canonical_options: list[CanonicalOption]) -> list[int]:
    """Return all canonical option IDs whose exact or normalized text matches `text` (no substring matching)."""
    raw = str(text).strip()
    tn = normalize_for_match(raw)
    tn_compact = re.sub(r"\s+", "", tn)
    matches: list[int] = []
    for opt in canonical_options:
        if not opt.visible:
            continue
        if raw and opt.exact_text and raw == opt.exact_text:
            matches.append(opt.option_id)
            continue
        cn = opt.normalized_text
        cn_compact = re.sub(r"\s+", "", cn)
        if tn and cn and (tn == cn or tn_compact == cn_compact):
            matches.append(opt.option_id)
    return matches


def find_ids_by_text(sel_texts: list[str], options: list[dict[str, Any]]) -> list[int]:
    """Map AI-returned option strings to DOM option IDs using unambiguous exact matches first."""
    matched: list[int] = []
    for t in sel_texts:
        tn = normalize_for_match(t)
        tn_compact = re.sub(r"\s+", "", tn)
        if not tn:
            continue

        exact_matches: list[int] = []
        for o in options:
            if o.get("visible") is False:
                continue
            cand = o.get("text") or o.get("rawText") or ""
            cn = normalize_for_match(cand)
            cn_compact = re.sub(r"\s+", "", cn)
            if cn and (tn == cn or tn_compact == cn_compact):
                oid = o.get("id")
                if oid is not None:
                    exact_matches.append(int(oid))

        if len(exact_matches) == 1:
            if exact_matches[0] not in matched:
                matched.append(exact_matches[0])
            continue
        if len(exact_matches) > 1:
            # Duplicate option texts: cannot disambiguate by text alone
            continue

        # Only accept substring match if it uniquely identifies a single option
        sub_matches: list[int] = []
        for o in options:
            if o.get("visible") is False:
                continue
            cand = o.get("text") or o.get("rawText") or ""
            cn = normalize_for_match(cand)
            if cn and (tn in cn or cn in tn):
                oid = o.get("id")
                if oid is not None:
                    sub_matches.append(int(oid))
        if len(sub_matches) == 1 and sub_matches[0] not in matched:
            matched.append(sub_matches[0])
    return matched


def is_option_selected(tab: Any, oid: int) -> bool:
    """Reconstructed `bot.py:694` — checks whether option `oid` is selected in DOM."""
    js = f"""() => {{
        const el = document.querySelector('[data-bot-opt-id="{oid}"]');
        if (!el) return false;
        if (el.getAttribute('aria-checked') === 'true') return true;
        if (el.querySelector('input:checked, [aria-checked="true"]')) return true;
        const cls = ((el.className && typeof el.className === 'string') ? el.className : '').toLowerCase();
        if (cls.includes('selected') || cls.includes('active')) {{
            const r = el.getBoundingClientRect();
            if (r.width > 0) return true;
        }}
        const inner = el.querySelector('input[type="radio"], input[type="checkbox"]');
        if (inner && inner.checked) return true;
        if (el.getAttribute('data-selected') === 'true') return true;
        return false;
    }}"""
    try:
        return bool(tab.evaluate(js))
    except Exception:
        return False


def get_option_center(tab: Any, oid: int) -> dict[str, float] | None:
    """Reconstructed `bot.py:714` — scrolls option into view and returns click coordinates."""
    js = f"""() => {{
        const el = document.querySelector('[data-bot-opt-id="{oid}"]');
        if (!el) return null;
        el.scrollIntoView({{block:'center', inline:'nearest'}});
        const r = el.getBoundingClientRect();
        let cx = r.left + r.width/2;
        let cy = r.top + r.height/2;
        let radioX = r.left + 28;
        return {{cx: cx, cy: cy, radioX: radioX, left: r.left, top: r.top, width: r.width, height: r.height}};
    }}"""
    try:
        return tab.evaluate(js)
    except Exception:
        return None


def click_option_by_id(tab: Any, oid: int, fallback_rect: dict[str, float] | None = None) -> bool:
    """Reconstructed `bot.py:732` — clicks an MCQ option using Playwright locator / mouse / DOM."""
    try:
        tab.bring_to_front()
    except Exception:
        pass

    for attempt in range(3):
        try:
            loc = tab.locator(f'[data-bot-opt-id="{oid}"]').first
            if loc.count() > 0:
                loc.scroll_into_view_if_needed(timeout=1200)
                time.sleep(0.05)
                inner = loc.locator('input, [role="radio"], [role="checkbox"], label').first
                if inner.count() > 0:
                    inner.click(timeout=800)
                else:
                    loc.click(timeout=800)
                time.sleep(0.08)
                if is_option_selected(tab, oid):
                    return True
        except Exception:
            pass

        pt = get_option_center(tab, oid)
        if not pt and fallback_rect:
            pt = {
                "cx": fallback_rect["left"] + fallback_rect["width"] / 2,
                "cy": fallback_rect["top"] + fallback_rect["height"] / 2,
                "radioX": fallback_rect["left"] + 28,
            }
        if pt:
            try:
                tab.mouse.click(pt["radioX"], pt["cy"])
                time.sleep(0.08)
                if is_option_selected(tab, oid):
                    return True
                tab.mouse.click(pt["cx"], pt["cy"])
                time.sleep(0.08)
                if is_option_selected(tab, oid):
                    return True
            except Exception:
                pass

        try:
            tab.evaluate(
                f"""() => {{
                    const el = document.querySelector('[data-bot-opt-id="{oid}"]');
                    if (!el) return;
                    el.scrollIntoView({{block:'center'}});
                    const opts = {{bubbles:true, cancelable:true, view:window}};
                    const targets = [el, el.querySelector('input'), el.querySelector('label'), el.querySelector('[role="radio"]'), el.querySelector('span')].filter(Boolean);
                    for (const t of targets) {{
                        try {{
                            t.dispatchEvent(new MouseEvent('mousedown', opts));
                            t.dispatchEvent(new MouseEvent('mouseup', opts));
                            t.click();
                            t.dispatchEvent(new MouseEvent('click', opts));
                        }} catch(e) {{}}
                    }}
                }}"""
            )
            time.sleep(0.08)
            if is_option_selected(tab, oid):
                return True
        except Exception:
            pass

    return False


def verify_exact_selection(tab: Any, intended_ids: list[int], total_options: int) -> tuple[bool, str]:
    """Verify intended options are selected AND no unintended options remain selected."""
    if not intended_ids:
        return False, "No intended option IDs."
    for oid in intended_ids:
        if not is_option_selected(tab, oid):
            return False, f"Intended option [{oid}] is not selected in DOM."
    intended_set = set(intended_ids)
    for oid in range(total_options):
        if oid not in intended_set and is_option_selected(tab, oid):
            return False, f"Unintended option [{oid}] remained selected in DOM."
    return True, ""


def clear_unintended_selections(tab: Any, intended_ids: list[int], options: list[dict[str, Any]]) -> None:
    """Deselect any checkbox options that are selected but not in `intended_ids`."""
    intended_set = set(intended_ids)
    for opt in options:
        oid = int(opt.get("id", -1))
        if oid < 0 or oid in intended_set:
            continue
        if opt.get("inputType") == "checkbox" and is_option_selected(tab, oid):
            click_option_by_id(tab, oid, opt.get("rect"))


def fill_input_blanks(tab: Any, fill_values: list[Any], *, preserve_whitespace: bool = False) -> bool:
    """Reconstructed `bot.py:805` — populates `[data-bot-blank-id]` inputs or answer textareas."""
    try:
        for idx, val in enumerate(fill_values):
            raw = str(val).replace("\r\n", "\n")
            val_str = raw.strip("\r\n") if preserve_whitespace else raw.strip()
            tab.evaluate(_FILL_BLANKS_JS, [idx, val_str])
            time.sleep(0.05)
        return True
    except Exception:
        return False


def click_submit_or_next(tab: Any, action: str = "submit") -> str | None:
    """Reconstructed `bot.py:831` — clicks Submit or Next button when explicitly requested."""
    try:
        tab.bring_to_front()
    except Exception:
        pass
    try:
        return tab.evaluate(_CLICK_SUBMIT_OR_NEXT_JS, action)
    except Exception:
        return None


def inspect_control_state(tab: Any) -> dict[str, Any]:
    """Inspect visibility and enabled state of Submit and Next controls."""
    try:
        res = tab.evaluate(_INSPECT_CONTROL_STATE_JS)
        if isinstance(res, dict) and res.get("supported"):
            return res
    except Exception:
        pass
    return {"supported": False}


def has_selected_answer(tab: Any, selected_ids: list[int] | None = None, fill_values: list[str] | None = None) -> bool:
    """Verify at least one option is selected or at least one blank is non-empty."""
    if selected_ids:
        return any(is_option_selected(tab, oid) for oid in selected_ids)
    if fill_values:
        try:
            return bool(
                tab.evaluate(
                    """() => {
                        const blanks = Array.from(document.querySelectorAll('[data-bot-blank-id]'));
                        return blanks.some(b => ((b.isContentEditable ? b.innerText : b.value) || '').trim().length > 0);
                    }"""
                )
            )
        except Exception:
            return True
    try:
        return bool(
            tab.evaluate(
                """() => {
                    const opts = Array.from(document.querySelectorAll('[data-bot-opt-id]'));
                    return opts.some(el =>
                        el.getAttribute('aria-checked') === 'true'
                        || !!el.querySelector('input:checked, [aria-checked="true"]')
                        || el.getAttribute('data-selected') === 'true'
                    );
                }"""
            )
        )
    except Exception:
        return False


def wait_and_click_submit(
    tab: Any,
    timeout_s: float = 3.0,
    poll_s: float = 0.1,
    should_stop: Callable[[], bool] | None = None,
) -> tuple[str | None, str]:
    """Wait for an enabled Submit button, click it, and return `(clicked_label, error_reason)`."""
    deadline = time.time() + timeout_s
    last_state: dict[str, Any] = {}

    while time.time() < deadline:
        if should_stop and should_stop():
            return None, "Stopped by user."
        state = inspect_control_state(tab)
        if not state.get("supported"):
            clicked = click_submit_or_next(tab, "submit")
            if clicked:
                return str(clicked), ""
            time.sleep(poll_s)
            continue

        last_state = state
        if state.get("submitPresent") and state.get("submitEnabled"):
            clicked = click_submit_or_next(tab, "submit")
            if clicked:
                return str(clicked), ""
        time.sleep(poll_s)

    if last_state.get("submitPresent") and not last_state.get("submitEnabled"):
        return None, f"Submit button ('{last_state.get('submitLabel') or 'submit'}') is disabled."
    return None, "Submit button not found on page."


def verify_submission_accepted(
    tab: Any,
    previous_fingerprint: str,
    timeout_s: float = 3.5,
    poll_s: float = 0.1,
    should_stop: Callable[[], bool] | None = None,
) -> tuple[bool, str]:
    """Verify that the portal accepted the submission (transition, feedback/next, or disabled/removed submit)."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if should_stop and should_stop():
            return False, "Stopped by user."
        if is_practice_completed(tab):
            return True, "Practice completed"

        state = inspect_control_state(tab)
        if not state.get("supported"):
            return True, "Submitted"

        if state.get("hasNext") or not state.get("submitPresent") or not state.get("submitEnabled"):
            return True, "Submission accepted by portal"

        try:
            data = extract_mcq_and_blanks(tab)
            if data and compute_question_fingerprint(data) != previous_fingerprint:
                return True, "Next question loaded"
        except Exception:
            pass
        time.sleep(poll_s)

    return False, "Portal did not confirm submission (Submit button remained active and question did not change)."


_CHECK_COMPLETED_JS = """() => {
    const body = (document.body.innerText || "").toLowerCase();
    const completionPhrases = [
        "practice completed",
        "all questions completed",
        "you have completed",
        "quiz completed",
        "assessment completed",
        "scorecard",
        "your score"
    ];
    return completionPhrases.some(p => body.includes(p));
}"""


_TRANSIENT_FEEDBACK_RE = re.compile(
    r"\b(correct!?|incorrect!?|wrong answer|well done|try again|next question|submit answer|explanation:?)\b",
    re.IGNORECASE,
)


def compute_question_fingerprint(data: dict[str, Any]) -> str:
    """Compute a stable SHA-256 fingerprint for an extracted MCQ/blank payload."""
    raw_q = str(data.get("questionText", "")).strip()
    cleaned_q = _TRANSIENT_FEEDBACK_RE.sub("", raw_q)
    cleaned_q = re.sub(r"\s+", " ", cleaned_q).strip()
    normalized = {
        "q": cleaned_q,
        "c": str(data.get("codeText", "")).strip(),
        "opts": [str(o.get("text", "") or o.get("rawText", "")).strip() for o in (data.get("options") or [])],
        "blanks": [str(b.get("placeholder", "")).strip() for b in (data.get("blanks") or [])],
    }
    raw = json.dumps(normalized, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def extract_question_number(question_text: str) -> str:
    """Extract question number label (e.g., '2 / 10' or '#2') if visible in text."""
    if not question_text:
        return ""
    m = re.search(r"Question\s*(\d+\s*(?:/|of)\s*\d+)", question_text, re.IGNORECASE)
    if m:
        return m.group(1).replace("of", "/").strip()
    m2 = re.search(r"(?:Question|Q\.?)\s*#?\s*(\d{1,3})\b", question_text, re.IGNORECASE)
    if m2:
        return f"#{m2.group(1)}"
    return ""


def is_practice_completed(tab: Any) -> bool:
    """Detect whether the portal is displaying a practice completion/scorecard screen."""
    try:
        return bool(tab.evaluate(_CHECK_COMPLETED_JS))
    except Exception:
        return False


def wait_for_next_question(
    tab: Any,
    previous_fingerprint: str,
    timeout_s: float = 12.0,
    poll_s: float = 0.25,
    should_stop: Callable[[], bool] | None = None,
    previous_data: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Wait for the portal to load a new question or completion screen after submission.

    Returns `(status, fresh_data)` where status is one of:
    `'next_loaded'`, `'completed'`, `'stopped'`, `'timeout'`.
    """
    deadline = time.time() + timeout_s
    tried_next_click = False
    prev_opts = [
        str(o.get("text", "") or o.get("rawText", "")).strip()
        for o in ((previous_data or {}).get("options") or [])
    ]
    prev_code = str((previous_data or {}).get("codeText", "")).strip()
    prev_qnum = extract_question_number(str((previous_data or {}).get("questionText", "")))

    while time.time() < deadline:
        if should_stop and should_stop():
            return "stopped", None

        if is_practice_completed(tab):
            return "completed", None

        ctrl = inspect_control_state(tab)
        if ctrl.get("supported") and ctrl.get("hasNext") and not ctrl.get("submitEnabled"):
            try:
                click_submit_or_next(tab, "next")
            except Exception:
                pass
            time.sleep(poll_s)
            continue

        try:
            data = extract_mcq_and_blanks(tab)
            has_items = bool(data.get("options") or data.get("blanks"))
            if has_items:
                fp = compute_question_fingerprint(data)
                if fp != previous_fingerprint:
                    cur_opts = [
                        str(o.get("text", "") or o.get("rawText", "")).strip()
                        for o in (data.get("options") or [])
                    ]
                    cur_code = str(data.get("codeText", "")).strip()
                    cur_qnum = extract_question_number(str(data.get("questionText", "")))
                    same_core = (
                        bool(prev_opts)
                        and cur_opts == prev_opts
                        and cur_code == prev_code
                        and (not prev_qnum or cur_qnum == prev_qnum)
                    )
                    if not same_core:
                        if not ctrl.get("supported") or ctrl.get("submitEnabled") or ctrl.get("submitPresent"):
                            time.sleep(min(0.15, poll_s))
                            fresh_data = extract_mcq_and_blanks(tab)
                            return "next_loaded", fresh_data
        except Exception:
            pass

        if not tried_next_click and (deadline - time.time()) < (timeout_s * 0.6):
            tried_next_click = True
            try:
                click_submit_or_next(tab, "next")
            except Exception:
                pass

        time.sleep(poll_s)

    if is_practice_completed(tab):
        return "completed", None
    return "timeout", None
