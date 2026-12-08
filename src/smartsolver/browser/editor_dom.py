"""Code editor DOM detection, code injection (API-first, no clipboard paste), and testcase reader.

Reconstructed from `bot.pyc` (`L1015-1401`):
`get_active_editor_code`, `extract_coding_context`, `click_editor_language_tab`,
`get_editor_focus_point`, `type_code_via_keyboard`, `inject_code_into_editor`,
`click_run_and_read_testcases`.
"""

from __future__ import annotations

import time
from typing import Any, Callable


_GET_ACTIVE_EDITOR_CODE_JS = """() => {
    const domEditors = Array.from(document.querySelectorAll('.monaco-editor, .ace_editor, .cm-editor, .CodeMirror')).filter(el => {
        const r = el.getBoundingClientRect(); return r.width > 80 && r.height > 60;
    });
    for (const rootEl of domEditors) {
        try {
            const aceInst = (rootEl.env && rootEl.env.editor) || (window.ace && window.ace.edit(rootEl));
            if (aceInst && typeof aceInst.getValue === 'function') {
                const v = aceInst.getValue();
                if (v && v.trim()) return v;
            }
        } catch (e) {}
        let fiber = null; let el = rootEl;
        for (let i = 0; i < 6 && el && !fiber; i++) {
            const k = Object.keys(el).find(key => key.startsWith('__reactFiber$') || key.startsWith('__reactInternalInstance$'));
            if (k) fiber = el[k];
            el = el.parentElement;
        }
        let curr = fiber;
        for (let step = 0; step < 45 && curr; step++) {
            const inst = curr.stateNode;
            if (inst && typeof inst === 'object') {
                try {
                    if (typeof inst.getValue === 'function') return inst.getValue() || "";
                    if (inst.editor && typeof inst.editor.getValue === 'function') return inst.editor.getValue() || "";
                } catch (e) {}
            }
            for (let h = curr.memoizedState; h; h = h.next) {
                const s = h.memoizedState;
                const refObj = (s && typeof s === 'object' && 'current' in s) ? s.current : s;
                if (refObj && typeof refObj === 'object') {
                    try {
                        if (typeof refObj.getValue === 'function') return refObj.getValue() || "";
                        if (refObj.editor && typeof refObj.editor.getValue === 'function') return refObj.editor.getValue() || "";
                        if (refObj.state && refObj.state.doc && typeof refObj.state.doc.toString === 'function') { return refObj.state.doc.toString() || ""; }
                    } catch (e) {}
                }
            }
            curr = curr.return;
        }
        const lines = Array.from(rootEl.querySelectorAll('.view-line, .ace_line, .cm-line')).map(l => l.innerText).join('\\n');
        if (lines.trim()) return lines;
    }
    return "";
}"""

_EXTRACT_CODING_CONTEXT_JS = """async () => {
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    const allDivs = Array.from(document.querySelectorAll('div, section, aside, main'));
    for (const d of allDivs) {
        const r = d.getBoundingClientRect();
        if (r.left < window.innerWidth * 0.45 && r.height > 200 && d.scrollHeight > d.clientHeight + 20) {
            d.scrollTop = d.scrollHeight; await sleep(100); d.scrollTop = 0;
        }
    }
    let descriptionText = "";
    const leftContainers = allDivs.filter(d => {
        const r = d.getBoundingClientRect();
        return r.left < 100 && r.width > 220 && r.width < window.innerWidth * 0.65 && r.height > 250;
    });
    if (leftContainers.length > 0) {
        leftContainers.sort((a, b) => (b.innerText || "").length - (a.innerText || "").length);
        descriptionText = leftContainers[0].innerText || "";
    } else { descriptionText = document.body.innerText || ""; }
    const imgUrls = [];
    document.querySelectorAll('img').forEach(img => {
        const src = img.src || "";
        if (src && !src.includes("logo") && !src.includes("avatar")) { imgUrls.push({ src: src, alt: img.alt || "" }); }
    });
    const editors = Array.from(document.querySelectorAll('.ace_editor, .monaco-editor, .CodeMirror, .cm-editor')).filter(el => {
        const r = el.getBoundingClientRect(); return r.width > 80 && r.height > 60;
    });
    const aceLeft = editors.length > 0 ? editors[0].getBoundingClientRect().left : 250;
    const aceTop = editors.length > 0 ? editors[0].getBoundingClientRect().top : 250;
    const webTabNames = ["HTML", "CSS", "JAVASCRIPT", "JS"];
    const allEls = Array.from(document.querySelectorAll('button, [role="tab"], li, a, div, span'));
    const foundTabs = [];
    for (const el of allEls) {
        if (el.closest('.ace_editor, .monaco-editor, .cm-editor')) continue;
        if (el.children.length > 2) continue;
        const r = el.getBoundingClientRect();
        if (r.width < 18 || r.width > 220 || r.height < 14 || r.height > 70) continue;
        if (r.top < 35 || r.top > aceTop + 30 || r.left < aceLeft - 80) continue;
        const t = (el.innerText || "").trim().toUpperCase();
        if (webTabNames.includes(t) && !foundTabs.includes(t)) { foundTabs.push(t); }
    }
    return { description: descriptionText.substring(0, 12000), images: imgUrls, editorTabs: foundTabs };
}"""

_CLICK_LANGUAGE_TAB_JS = """(lang) => {
    const targets = [lang.toUpperCase()];
    if (lang.toUpperCase() === "JAVASCRIPT") targets.push("JS");
    if (lang.toUpperCase() === "JS") targets.push("JAVASCRIPT");
    const editors = Array.from(document.querySelectorAll('.ace_editor, .monaco-editor, .CodeMirror, .cm-editor')).filter(el => {
        const r = el.getBoundingClientRect(); return r.width > 80 && r.height > 60;
    });
    const aceLeft = editors.length > 0 ? editors[0].getBoundingClientRect().left : 250;
    const aceTop = editors.length > 0 ? editors[0].getBoundingClientRect().top : 250;
    const allEls = Array.from(document.querySelectorAll('button, [role="tab"], li, a, div, span'));
    let bestEl = null;
    for (const el of allEls) {
        if (el.closest('.ace_editor, .monaco-editor, .cm-editor')) continue;
        if (el.children.length > 2) continue;
        const r = el.getBoundingClientRect();
        if (r.width < 18 || r.width > 220 || r.height < 14 || r.height > 70) continue;
        if (r.top < 35 || r.top > aceTop + 30 || r.left < aceLeft - 80) continue;
        const t = (el.innerText || "").trim().toUpperCase();
        if (targets.includes(t)) { bestEl = el; if (el.children.length === 0) break; }
    }
    if (bestEl) {
        bestEl.click();
        if (bestEl.parentElement) bestEl.parentElement.click();
        const br = bestEl.getBoundingClientRect();
        return { x: br.left + br.width / 2, y: br.top + br.height / 2 };
    }
    return null;
}"""

_GET_EDITOR_FOCUS_JS = """() => {
    const editors = Array.from(document.querySelectorAll('.monaco-editor, .ace_editor, .cm-editor, .CodeMirror')).filter(el => {
        const r = el.getBoundingClientRect(); return r.width > 80 && r.height > 60;
    });
    if (editors.length > 0) {
        const ed = editors[0];
        const r = ed.getBoundingClientRect();
        const input = ed.querySelector('textarea.inputarea, textarea.ace_text-input, .cm-content, textarea');
        if (input) input.focus();
        return { x: r.left + Math.min(140, r.width / 2), y: r.top + Math.min(70, r.height / 2) };
    }
    const buttons = Array.from(document.querySelectorAll('button, [role="button"]'));
    for (const b of buttons) {
        const t = (b.innerText || "").trim().toLowerCase();
        if (t === "run" || t === "submit") {
            const br = b.getBoundingClientRect();
            if (br.top > 200 && br.left > 300) { return { x: br.left - 120, y: Math.max(160, br.top - 160) }; }
        }
    }
    return { x: Math.floor(window.innerWidth * 0.68), y: 260 };
}"""

_DISABLE_ACE_BEHAVIOURS_JS = """() => {
    document.querySelectorAll('.ace_editor').forEach(aceEl => {
        try {
            const ed = (aceEl.env && aceEl.env.editor) || (window.ace && window.ace.edit(aceEl));
            if (ed && ed.setOption) { ed.setOption("behavioursEnabled", false); ed.setOption("autoIndent", false); }
        } catch (e) {}
    });
}"""

_INJECT_EDITOR_API_JS = """(code) => {
    let targetEditors = Array.from(document.querySelectorAll('.monaco-editor, .ace_editor, .cm-editor, .CodeMirror')).filter(el => {
        const r = el.getBoundingClientRect(); return r.width > 80 && r.height > 60;
    });
    const buttons = Array.from(document.querySelectorAll('button, [role="button"]'));
    for (const b of buttons) {
        const t = (b.innerText || "").trim().toLowerCase();
        if (t === "run" || t === "submit") {
            const br = b.getBoundingClientRect();
            if (br.top > 200 && br.left > 300) {
                const hit = document.elementFromPoint(br.left - 120, Math.max(160, br.top - 160));
                if (hit && !targetEditors.includes(hit)) targetEditors.push(hit);
            }
        }
    }
    let updatedEditor = false; let calledOnChange = false;
    for (const el of targetEditors) {
        try {
            const aceInst = (el.env && el.env.editor) || (window.ace && window.ace.edit(el));
            if (aceInst && typeof aceInst.setValue === 'function') {
                aceInst.setOption && aceInst.setOption("behavioursEnabled", false);
                aceInst.setValue(code, 1);
                aceInst.clearSelection && aceInst.clearSelection();
                updatedEditor = true;
            }
        } catch (e) {}
    }
    for (const startEl of targetEditors) {
        let fiber = null; let el = startEl;
        for (let i = 0; i < 8 && el && !fiber; i++) {
            const k = Object.keys(el).find(key => key.startsWith('__reactFiber$') || key.startsWith('__reactInternalInstance$'));
            if (k) fiber = el[k];
            el = el.parentElement;
        }
        let curr = fiber;
        for (let step = 0; step < 45 && curr; step++) {
            const inst = curr.stateNode;
            if (inst && typeof inst === 'object') {
                try {
                    const ed = inst.editor || inst;
                    if (ed && typeof ed.setValue === 'function') { ed.setValue(code, 1); updatedEditor = true; }
                } catch (e) {}
            }
            for (let h = curr.memoizedState; h; h = h.next) {
                const s = h.memoizedState;
                const candidates = [s, (s && typeof s === 'object' && 'current' in s) ? s.current : null];
                for (const obj of candidates) {
                    if (!obj || typeof obj !== 'object') continue;
                    try {
                        if (typeof obj.executeEdits === 'function' && typeof obj.getModel === 'function') {
                            const model = obj.getModel();
                            if (model && typeof model.getFullModelRange === 'function') {
                                obj.executeEdits('keyboard', [{ range: model.getFullModelRange(), text: code, forceMoveMarkers: true }]);
                            }
                            if (typeof obj.setValue === 'function') obj.setValue(code);
                            updatedEditor = true;
                        } else if (typeof obj.setValue === 'function' && typeof obj.getValue === 'function') {
                            obj.setValue(code, 1); updatedEditor = true;
                        } else if (obj.editor && typeof obj.editor.setValue === 'function') {
                            obj.editor.setValue(code, 1); updatedEditor = true;
                        } else if (typeof obj.dispatch === 'function' && obj.state && obj.state.doc) {
                            obj.dispatch({ changes: { from: 0, to: obj.state.doc.length, insert: code } }); updatedEditor = true;
                        }
                    } catch (e) {}
                }
            }
            const props = curr.memoizedProps;
            if (props && typeof props === 'object' && typeof props.onChange === 'function') {
                if ('value' in props || 'defaultValue' in props || 'language' in props || 'mode' in props || 'theme' in props || 'height' in props || 'options' in props) {
                    try { props.onChange(code); calledOnChange = true; } catch (e) {}
                }
            }
            curr = curr.return;
        }
    }
    return { updatedEditor, calledOnChange };
}"""

_SNAPSHOT_EXECUTION_PANEL_JS = """() => {
    const editors = Array.from(document.querySelectorAll('.ace_editor, .monaco-editor, .CodeMirror, .cm-editor')).filter(el => {
        const r = el.getBoundingClientRect(); return r.width > 80 && r.height > 60;
    });
    const editorLeft = editors.length > 0 ? Math.max(200, editors[0].getBoundingClientRect().left - 40) : 260;
    const allDivs = Array.from(document.querySelectorAll('div, section, pre'));
    let parts = [];
    for (const d of allDivs) {
        if (d.closest('.ace_editor, .monaco-editor, .CodeMirror, .cm-editor, nav, header')) continue;
        const r = d.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        if (editors.length > 0 && r.right < editorLeft) continue;
        const t = (d.innerText || "").trim();
        if (!t || t.length > 4000) continue;
        if (/(testcase|test case|case\\s*1|case\\s*2|compiled|output|error|passed|failed|default_test)/i.test(t)) {
            parts.push(t.slice(0, 300));
        }
    }
    const body = (document.body && document.body.innerText) || "";
    const isRunning = /Running\\.\\.\\.|Evaluating\\.\\.\\.|Judging\\.\\.\\.|Executing\\.\\.\\./i.test(body);
    return { sig: parts.slice(0, 6).join("|"), isRunning };
}"""

_CLICK_RUN_JS = """() => {
    const buttons = Array.from(document.querySelectorAll('button, [role="button"], a'));
    for (const b of buttons) {
        const cls = (typeof b.className === 'string' ? b.className : '').toLowerCase();
        if (b.disabled || b.getAttribute('aria-disabled') === 'true' || cls.includes('disabled')) continue;
        const t = (b.innerText || "").trim().toLowerCase().replace(/\\s+/g, ' ');
        if (t === "run" || t === "run code" || t === "run tests" || t === "test") {
            const r = b.getBoundingClientRect();
            if (r.width > 0 && r.height > 0) {
                b.scrollIntoView({ block: 'center' });
                b.click();
                return true;
            }
        }
    }
    return false;
}"""

_READ_TESTCASES_JS = """() => {
    const body = document.body.innerText || "";
    const editors = Array.from(document.querySelectorAll('.ace_editor, .monaco-editor, .CodeMirror, .cm-editor')).filter(el => {
        const r = el.getBoundingClientRect(); return r.width > 80 && r.height > 60;
    });
    const editorLeft = editors.length > 0 ? Math.max(200, editors[0].getBoundingClientRect().left - 40) : 0;

    // Detect active execution / loading state first
    const bodyRunning = /Running\\.\\.\\.|Evaluating\\.\\.\\.|Judging\\.\\.\\.|Executing\\.\\.\\.|Running Test Cases/i.test(body);
    if (bodyRunning) return { done: false, running: true };

    const allDivs = Array.from(document.querySelectorAll('div, section, pre'));
    let tcSection = "";
    const redFailedLines = [];
    for (const d of allDivs) {
        if (d.closest('.ace_editor, .monaco-editor, .CodeMirror, .cm-editor, nav, header')) continue;
        const r = d.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        // Skip left problem statement panel when split layout is present
        if (editorLeft > 200 && r.right < editorLeft && r.top < 280) continue;
        const t = (d.innerText || "").trim();
        if (!t || t.length > 6000) continue;
        const looksLikeExecPanel = (
            (t.includes("Total") && t.includes("Passed") && t.includes("Failed"))
            || /Test\\s*Cases?|Case\\s*1|Case\\s*2|default_test|Compilation Error|Runtime Error|AssertionError|Compiled Successfully|Output Mismatch/i.test(t)
        );
        if (looksLikeExecPanel && (r.top > 140 || editors.length === 0)) {
            if (d.scrollHeight >= d.clientHeight && d.clientHeight > 60) {
                d.scrollTop = d.scrollHeight;
            }
            if (t.length > tcSection.length) { tcSection = t; }
        }
    }

    const searchScope = tcSection || "";
    const scopeLower = searchScope.toLowerCase();

    const candidateRows = Array.from(document.querySelectorAll('li, div, p, span, button'));
    let greenCaseCount = 0; let redCaseCount = 0;
    let case1Status = ""; let case2Status = "";
    for (const row of candidateRows) {
        if (row.closest('.ace_editor, .monaco-editor, .CodeMirror, .cm-editor, nav, header')) continue;
        const r = row.getBoundingClientRect();
        if (r.top < 160 || r.height === 0 || r.height > 140) continue;
        if (editorLeft > 200 && r.right < editorLeft) continue;
        const txt = (row.innerText || "").trim().replace(/\\s+/g, ' ');
        if (txt.length < 4 || txt.length > 350) continue;
        const low = txt.toLowerCase();
        const html = (row.innerHTML || "").toLowerCase();
        const cls = (row.className && typeof row.className === 'string') ? row.className.toLowerCase() : "";
        const styleColor = window.getComputedStyle(row).color || "";
        const bgColor = window.getComputedStyle(row).backgroundColor || "";
        const hasRedIndicator = (
            cls.includes("fail") || cls.includes("error") || cls.includes("wrong")
            || html.includes("#ef4444") || html.includes("#dc2626") || html.includes("#f43f5e")
            || html.includes("#d32f2f") || html.includes("#e53935")
            || html.includes("rgb(239, 68, 68)") || html.includes("rgb(220, 38, 38)")
            || styleColor.includes("239, 68, 68") || styleColor.includes("220, 38, 38")
            || txt.includes("✗") || txt.includes("×") || /\\bfailed\\b/i.test(low)
        );
        const hasGreenIndicator = (
            cls.includes("pass") || cls.includes("success")
            || html.includes("#22c55e") || html.includes("#16a34a") || html.includes("#10b981")
            || html.includes("#28a745") || html.includes("#4caf50") || html.includes("#15803d")
            || html.includes("rgb(34, 197, 94)") || html.includes("rgb(22, 163, 74)")
            || styleColor.includes("34, 197, 94") || styleColor.includes("22, 163, 74")
            || bgColor.includes("34, 197, 94") || bgColor.includes("22, 163, 74")
            || txt.includes("✓") || txt.includes("✔") || /\\bpassed\\b/i.test(low)
        );
        const isCase1 = /\\b(?:test\\s*)?case\\s*1\\b/i.test(low);
        const isCase2 = /\\b(?:test\\s*)?case\\s*2\\b/i.test(low);
        if (isCase1) {
            if (hasRedIndicator) case1Status = "Failed";
            else if (hasGreenIndicator) case1Status = "Passed";
        } else if (isCase2) {
            if (hasRedIndicator) case2Status = "Failed";
            else if (hasGreenIndicator) case2Status = "Passed";
        }
        if (/^(?:test\\s*)?case\\s*\\d+/i.test(low)) {
            if (hasRedIndicator) redCaseCount++;
            else if (hasGreenIndicator) greenCaseCount++;
        }
        if (hasRedIndicator && txt.length >= 6 && !redFailedLines.includes(txt)) { redFailedLines.push(txt); }
    }

    // Parse counts strictly within the execution/testcase section (fallback to body only for exact CCBP summary banner)
    const countText = searchScope || body;
    const failMatch = countText.match(/Failed\\s*[:\\-]?\\s*(\\d+)/i);
    const passMatch = countText.match(/Passed\\s*[:\\-]?\\s*(\\d+)/i);
    const totalMatch = countText.match(/Total\\s*[:\\-]?\\s*(\\d+)/i);
    if (failMatch && passMatch) {
        const failed = parseInt(failMatch[1], 10);
        const passed = parseInt(passMatch[1], 10);
        const total = totalMatch ? parseInt(totalMatch[1], 10) : (passed + failed);
        if (total > 0) {
            const extraRed = redFailedLines.length > 0 ? "\\nEXACT FAILED TESTCASES (RED ICON):\\n- " + redFailedLines.join("\\n- ") : "";
            return {
                done: true,
                all_passed: failed === 0 && passed > 0,
                passed, failed, total,
                case1_passed: case1Status ? case1Status === "Passed" : (failed === 0 && passed >= 1),
                case2_passed: case2Status ? case2Status === "Passed" : (failed === 0 && passed >= 2),
                summary: (searchScope || tcSection) + extraRed,
            };
        }
    }

    // Fraction banner e.g. "2 / 2 Test Cases Passed" or "Passed 2/2"
    const fracPass = scopeLower.match(/(\\d+)\\s*\\/\\s*(\\d+)\\s*(?:test\\s*cases?|cases?)?\\s*passed/i) || scopeLower.match(/passed\\s*[:\\-]?\\s*(\\d+)\\s*\\/\\s*(\\d+)/i);
    if (fracPass) {
        const passed = parseInt(fracPass[1], 10);
        const total = parseInt(fracPass[2], 10);
        const failed = Math.max(0, total - passed);
        if (total > 0) {
            return {
                done: true,
                all_passed: failed === 0 && passed > 0,
                passed, failed, total,
                case1_passed: case1Status ? case1Status === "Passed" : (failed === 0 && passed >= 1),
                case2_passed: case2Status ? case2Status === "Passed" : (failed === 0 && passed >= 2),
                summary: searchScope,
            };
        }
    }

    const hasExplicitError = (
        /Runtime Error|Compilation Error|SyntaxError|IndentationError|AssertionError|NameError|TypeError|AttributeError|KeyError|IndexError|ZeroDivisionError|Traceback|Wrong Answer|Output Mismatch|Test\\s*Case\\s*Failed|Assertion\\s*Failed/i.test(searchScope)
    );
    const hasInternalTestPass = (
        /(?:all\\s+(?:internal\\s+|default\\s+)?test\\s*cases?\\s+passed|internal\\s+tests?\\s+passed|default_test\\s+passed|all\\s+tests?\\s+passed|accepted|congratulations)/i.test(searchScope)
    );
    const hasCase12Pass = (case1Status === "Passed" && case2Status === "Passed");
    const compiledOnly = /compiled successfully/i.test(scopeLower) && !hasInternalTestPass && !hasCase12Pass && greenCaseCount === 0 && !hasExplicitError && redCaseCount === 0;
    if (compiledOnly) {
        return {
            done: true,
            all_passed: false,
            compiled_only: true,
            passed: 0,
            failed: 0,
            total: 0,
            summary: searchScope || "Compiled Successfully (no test pass confirmation yet).",
        };
    }

    const hasExplicitPass = hasInternalTestPass || hasCase12Pass || (greenCaseCount >= 2 && redCaseCount === 0 && !hasExplicitError) || (greenCaseCount > 0 && redCaseCount === 0 && !hasExplicitError);
    if (hasExplicitPass || hasExplicitError || (searchScope.includes("Expected Output") && (searchScope.includes("Actual Output") || searchScope.includes("Your Output") || searchScope.includes("Output")))) {
        let allOk = hasExplicitPass && !hasExplicitError && redCaseCount === 0;
        if (!allOk && !hasExplicitError && redCaseCount === 0) {
            const outMatch = searchScope.match(/(?:Your Output|Actual Output|Output)\\s*\\n([\\s\\S]*?)\\n\\s*Expected Output\\s*\\n([\\s\\S]*?)(?:\\n\\n|$)/i);
            if (outMatch && outMatch[1].trim() === outMatch[2].trim()) { allOk = true; }
        }
        return {
            done: true,
            all_passed: allOk,
            passed: allOk ? Math.max(greenCaseCount, hasCase12Pass ? 2 : 1) : greenCaseCount,
            failed: allOk ? 0 : Math.max(redCaseCount, 1),
            total: Math.max(greenCaseCount + redCaseCount, hasCase12Pass ? 2 : 1),
            case1_passed: case1Status ? case1Status === "Passed" : allOk,
            case2_passed: case2Status ? case2Status === "Passed" : (hasCase12Pass || (allOk && greenCaseCount >= 2)),
            internal_test_status: hasInternalTestPass ? "Passed" : (hasExplicitError ? "Failed" : ""),
            summary: searchScope,
        };
    }
    return { done: false, running: false };
}"""


def get_active_editor_code(tab: Any) -> str:
    """Reconstructed `bot.py:1015` — reads code from Ace, Monaco/React, or CodeMirror."""
    try:
        return str(tab.evaluate(_GET_ACTIVE_EDITOR_CODE_JS) or "")
    except Exception:
        return ""


def extract_coding_context(tab: Any) -> dict[str, Any]:
    """Reconstructed `bot.py:1065` — extracts description, images, and editor tabs."""
    return tab.evaluate(_EXTRACT_CODING_CONTEXT_JS)


def click_editor_language_tab(tab: Any, lang_name: str) -> bool:
    """Reconstructed `bot.py:1109` — clicks the requested editor language tab."""
    try:
        rect = tab.evaluate(_CLICK_LANGUAGE_TAB_JS, lang_name)
        if rect and isinstance(rect, dict):
            tab.mouse.click(rect["x"], rect["y"])
            time.sleep(0.18)
            return True
    except Exception:
        pass
    return False


def get_editor_focus_point(tab: Any) -> dict[str, float]:
    """Reconstructed `bot.py:1147` — focuses editor input and returns click point."""
    try:
        pt = tab.evaluate(_GET_EDITOR_FOCUS_JS)
        if pt and isinstance(pt, dict):
            return pt
    except Exception:
        pass
    return {"x": 800, "y": 260}


def type_code_via_keyboard(
    tab: Any,
    code_str: str,
    live_typing_mode: bool = False,
    should_stop: Callable[[], bool] | None = None,
) -> None:
    """Reconstructed `bot.py:1173` — types code directly via Playwright keyboard (no clipboard)."""
    pt = get_editor_focus_point(tab)
    try:
        tab.evaluate(_DISABLE_ACE_BEHAVIOURS_JS)
    except Exception:
        pass

    tab.mouse.click(pt["x"], pt["y"])
    time.sleep(0.08)
    tab.keyboard.press("Control+a")
    time.sleep(0.04)
    tab.keyboard.press("Backspace")
    time.sleep(0.05)

    lines = code_str.replace("\r\n", "\n").split("\n")
    for idx, line in enumerate(lines):
        if should_stop and should_stop():
            return
        if idx > 0:
            tab.keyboard.press("Enter")
            tab.keyboard.press("Shift+Home")
            tab.keyboard.press("Backspace")
        if live_typing_mode:
            for ch in line:
                if should_stop and should_stop():
                    return
                tab.keyboard.insert_text(ch)
                time.sleep(0.008)
            time.sleep(0.015)
        else:
            if line:
                tab.keyboard.insert_text(line)
    time.sleep(0.1)


def inject_code_into_editor(
    tab: Any,
    code_str: str,
    force_keyboard: bool = False,
    live_typing_mode: bool = False,
    should_stop: Callable[[], bool] | None = None,
) -> bool:
    """Reconstructed `bot.py:1214` — injects code via Ace/Monaco/CodeMirror/React APIs.

    Never uses clipboard paste (`Control+v`). Falls back to keyboard typing if
    supported editor APIs do not update the editor state.
    """
    if not code_str or not code_str.strip():
        return False

    if live_typing_mode or force_keyboard:
        type_code_via_keyboard(tab, code_str, live_typing_mode=live_typing_mode, should_stop=should_stop)
        return True

    try:
        res = tab.evaluate(_INJECT_EDITOR_API_JS, code_str)
        time.sleep(0.1)
        current_val = get_active_editor_code(tab)
        first_line = next((ln.strip() for ln in code_str.split("\n") if ln.strip()), "")
        if isinstance(res, dict) and (res.get("updatedEditor") or res.get("calledOnChange")):
            if not first_line or first_line in current_val:
                return True
        if isinstance(res, dict) and res.get("updatedEditor") and not res.get("calledOnChange"):
            pt = get_editor_focus_point(tab)
            tab.mouse.click(pt["x"], pt["y"])
            time.sleep(0.04)
            tab.keyboard.press("Control+End")
            tab.keyboard.insert_text(" ")
            tab.keyboard.press("Backspace")
            time.sleep(0.1)
            return True
    except Exception:
        pass

    type_code_via_keyboard(tab, code_str, live_typing_mode=False, should_stop=should_stop)
    return True


def click_run_and_read_testcases(
    tab: Any,
    current_code_to_retry: str | None = None,
    max_polls: int = 45,
    poll_sleep_s: float = 0.25,
    should_stop: Callable[[], bool] | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Clicks Run ONCE, tracks execution transition to reject stale results, and reads testcase outcome."""
    pre_sig = ""
    try:
        snap = tab.evaluate(_SNAPSHOT_EXECUTION_PANEL_JS)
        if isinstance(snap, dict):
            pre_sig = str(snap.get("sig") or "")
    except Exception:
        pre_sig = ""

    clicked = False
    try:
        clicked = bool(tab.evaluate(_CLICK_RUN_JS))
    except Exception:
        clicked = False

    if not clicked:
        return {
            "all_passed": False,
            "passed": 0,
            "failed": 0,
            "total": 0,
            "summary": "Run button not found or disabled.",
        }

    time.sleep(min(0.25, poll_sleep_s))

    try:
        needs_retry = bool(
            tab.evaluate(
                '() => { const body = document.body.innerText || ""; return body.includes("Write some code before running"); }'
            )
        )
    except Exception:
        needs_retry = False

    if needs_retry and current_code_to_retry:
        if log:
            log("Editor did not register API value; falling back to keyboard entry...")
        type_code_via_keyboard(tab, current_code_to_retry, should_stop=should_stop)
        time.sleep(0.15)
        try:
            tab.evaluate(_CLICK_RUN_JS)
        except Exception:
            pass
        time.sleep(min(0.25, poll_sleep_s))

    saw_running_state = False
    for poll_idx in range(max_polls):
        if should_stop and should_stop():
            return {"all_passed": False, "passed": 0, "failed": 0, "total": 0, "summary": "Stopped by user"}

        # Check current panel signature to verify execution state actually transitioned (anti-stale guard)
        cur_sig = ""
        if pre_sig:
            try:
                snap_now = tab.evaluate(_SNAPSHOT_EXECUTION_PANEL_JS)
                if isinstance(snap_now, dict):
                    cur_sig = str(snap_now.get("sig") or "")
                    if snap_now.get("isRunning"):
                        saw_running_state = True
            except Exception:
                pass

        try:
            status = tab.evaluate(_READ_TESTCASES_JS)
            if isinstance(status, dict):
                if status.get("running"):
                    saw_running_state = True
                elif status.get("done"):
                    # If there was a non-empty pre-run output AND nothing changed AND we never saw running/loading,
                    # wait briefly for the new Run to start rather than trusting a stale DOM indicator immediately!
                    if pre_sig and cur_sig == pre_sig and not saw_running_state and poll_idx < 4:
                        time.sleep(poll_sleep_s)
                        continue
                    if pre_sig and cur_sig == pre_sig and not saw_running_state:
                        res = dict(status)
                        res["all_passed"] = False
                        res["stale_result"] = True
                        res["summary"] = (
                            "Stale test indicator detected (execution panel did not update after clicking Run); refusing stale pass."
                        )
                        return res
                    return status
        except Exception:
            pass
        time.sleep(poll_sleep_s)

    return {
        "all_passed": False,
        "passed": 0,
        "failed": 0,
        "total": 0,
        "summary": "Evaluation timed out or no testcase summary detected.",
    }
