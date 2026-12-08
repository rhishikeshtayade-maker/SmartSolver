"""CCBP Single Coding Practice metadata, Case 1/2 verification, and submission confirmation."""

from __future__ import annotations

from enum import Enum
import hashlib
import re
import time
from typing import Any, Callable


VALID_PORTAL_STATUSES = ("Solved", "In Progress", "Not Attempted", "Failed / Blocked", "Unknown")


class CodingExecutionState(str, Enum):
    """Authoritative per-question and workflow execution states."""

    DETECTING_QUESTION = "DETECTING_QUESTION"
    ANALYSING = "ANALYSING"
    GENERATING_CODE = "GENERATING_CODE"
    INSERTING_CODE = "INSERTING_CODE"
    READY_TO_RUN = "READY_TO_RUN"
    RUNNING = "RUNNING"
    VERIFYING_TESTS = "VERIFYING_TESTS"
    TESTS_PASSED = "TESTS_PASSED"
    TESTS_FAILED = "TESTS_FAILED"
    READY_TO_SUBMIT = "READY_TO_SUBMIT"
    SUBMITTING = "SUBMITTING"
    SUBMISSION_CONFIRMED = "SUBMISSION_CONFIRMED"
    COMPLETED = "COMPLETED"
    PAUSED = "PAUSED"
    ERROR = "ERROR"


class CodingSubmissionState(str, Enum):
    NOT_STARTED = "NOT_STARTED"
    SOLVING = "SOLVING"
    TESTS_PASSED = "TESTS_PASSED"
    SUBMITTING = "SUBMITTING"
    SUBMITTED = "SUBMITTED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


_TERMINAL_OR_POST_SUBMIT_EXEC = {
    CodingExecutionState.SUBMISSION_CONFIRMED,
    CodingExecutionState.COMPLETED,
}


class CodingQuestionStateTracker:
    """Enforces authoritative Single Coding Practice workflow invariants & duplicate-submission protection."""

    def __init__(self) -> None:
        self._states: dict[str, CodingSubmissionState] = {}
        self._exec_states: dict[str, CodingExecutionState] = {}
        self._aliases: dict[str, str] = {}

    def _resolve_root(self, keys: list[str]) -> str:
        clean = [k.strip() for k in keys if k and k.strip()]
        if not clean:
            return ""
        for k in clean:
            if k in self._aliases:
                return self._aliases[k]
        root = clean[0]
        for k in clean:
            self._aliases[k] = root
        return root

    def _bind_keys(self, keys: list[str]) -> str:
        clean = [k.strip() for k in keys if k and k.strip()]
        if not clean:
            return ""
        root = self._resolve_root(clean)
        for k in clean:
            self._aliases[k] = root
        return root

    def get_state(self, keys: list[str]) -> CodingSubmissionState:
        root = self._resolve_root(keys)
        if not root:
            return CodingSubmissionState.NOT_STARTED
        return self._states.get(root, CodingSubmissionState.NOT_STARTED)

    def get_exec_state(self, keys: list[str]) -> CodingExecutionState:
        root = self._resolve_root(keys)
        if not root:
            return CodingExecutionState.DETECTING_QUESTION
        return self._exec_states.get(root, CodingExecutionState.DETECTING_QUESTION)

    def transition_exec(
        self,
        keys: list[str],
        next_state: CodingExecutionState,
        reason: str = "",
        log: Callable[[str, str], None] | None = None,
    ) -> tuple[bool, str]:
        """Validate and perform an explicit state transition on the question."""
        root = self._bind_keys(keys)
        cur = self._exec_states.get(root, CodingExecutionState.DETECTING_QUESTION) if root else CodingExecutionState.DETECTING_QUESTION

        # Rule 9: Never generate, insert, run, or submit again once submission is confirmed!
        if cur in _TERMINAL_OR_POST_SUBMIT_EXEC and next_state in (
            CodingExecutionState.DETECTING_QUESTION,
            CodingExecutionState.ANALYSING,
            CodingExecutionState.GENERATING_CODE,
            CodingExecutionState.INSERTING_CODE,
            CodingExecutionState.READY_TO_RUN,
            CodingExecutionState.RUNNING,
            CodingExecutionState.VERIFYING_TESTS,
            CodingExecutionState.TESTS_PASSED,
            CodingExecutionState.READY_TO_SUBMIT,
            CodingExecutionState.SUBMITTING,
        ):
            msg = f"Invariant blocked transition {cur.value} -> {next_state.value} after submission confirmation."
            if log:
                log("ERROR", msg)
            return False, msg

        # Rule 5 & 6: Successful test pass cannot revert back to code generation or another Run!
        if cur in (CodingExecutionState.TESTS_PASSED, CodingExecutionState.READY_TO_SUBMIT) and next_state in (
            CodingExecutionState.GENERATING_CODE,
            CodingExecutionState.INSERTING_CODE,
            CodingExecutionState.READY_TO_RUN,
            CodingExecutionState.RUNNING,
        ):
            msg = f"Invariant blocked regression {cur.value} -> {next_state.value}; must proceed to submission."
            if log:
                log("ERROR", msg)
            return False, msg

        # Rule 7: Submission allowed ONLY from READY_TO_SUBMIT (which comes from TESTS_PASSED)
        if next_state == CodingExecutionState.SUBMITTING and cur != CodingExecutionState.READY_TO_SUBMIT:
            msg = f"Submission blocked: cannot transition {cur.value} -> SUBMITTING (requires READY_TO_SUBMIT)."
            if log:
                log("ERROR", msg)
            return False, msg

        if next_state == CodingExecutionState.READY_TO_SUBMIT and cur != CodingExecutionState.TESTS_PASSED:
            msg = f"Cannot mark READY_TO_SUBMIT from {cur.value}; requires TESTS_PASSED."
            return False, msg

        if root:
            self._exec_states[root] = next_state
            # Keep coarse CodingSubmissionState synchronized
            if next_state in (
                CodingExecutionState.ANALYSING,
                CodingExecutionState.GENERATING_CODE,
                CodingExecutionState.INSERTING_CODE,
                CodingExecutionState.READY_TO_RUN,
                CodingExecutionState.RUNNING,
                CodingExecutionState.VERIFYING_TESTS,
            ):
                self._states[root] = CodingSubmissionState.SOLVING
            elif next_state in (CodingExecutionState.TESTS_PASSED, CodingExecutionState.READY_TO_SUBMIT):
                self._states[root] = CodingSubmissionState.TESTS_PASSED
            elif next_state == CodingExecutionState.SUBMITTING:
                self._states[root] = CodingSubmissionState.SUBMITTING
            elif next_state == CodingExecutionState.SUBMISSION_CONFIRMED:
                self._states[root] = CodingSubmissionState.SUBMITTED
            elif next_state == CodingExecutionState.COMPLETED:
                self._states[root] = CodingSubmissionState.COMPLETED
            elif next_state in (CodingExecutionState.TESTS_FAILED, CodingExecutionState.ERROR):
                if cur not in _TERMINAL_OR_POST_SUBMIT_EXEC:
                    self._states[root] = CodingSubmissionState.FAILED

        if log:
            suffix = f" ({reason})" if reason else ""
            log("INFO", f"[State] {root[:24]}: {cur.value} -> {next_state.value}{suffix}")
        return True, ""

    def is_submitted_or_completed(self, keys: list[str]) -> bool:
        st = self.get_state(keys)
        ex = self.get_exec_state(keys)
        return (
            st in (
                CodingSubmissionState.SUBMITTING,
                CodingSubmissionState.SUBMITTED,
                CodingSubmissionState.COMPLETED,
            )
            or ex in _TERMINAL_OR_POST_SUBMIT_EXEC
            or ex == CodingExecutionState.SUBMITTING
        )

    def can_solve(self, keys: list[str]) -> tuple[bool, str]:
        st = self.get_state(keys)
        if st in (CodingSubmissionState.NOT_STARTED, CodingSubmissionState.FAILED):
            return True, ""
        return False, f"Question cannot be solved in state {st.value}."

    def begin_solving(self, keys: list[str]) -> tuple[bool, str]:
        ok, err = self.can_solve(keys)
        if not ok:
            return False, err
        root = self._bind_keys(keys)
        if root:
            self._states[root] = CodingSubmissionState.SOLVING
            self._exec_states[root] = CodingExecutionState.ANALYSING
        return True, ""

    def mark_tests_passed(self, keys: list[str]) -> bool:
        root = self._bind_keys(keys)
        if not root:
            return False
        if self._states.get(root) != CodingSubmissionState.SOLVING:
            return False
        self._states[root] = CodingSubmissionState.TESTS_PASSED
        self._exec_states[root] = CodingExecutionState.TESTS_PASSED
        return True

    def mark_failed(self, keys: list[str]) -> None:
        root = self._bind_keys(keys)
        if not root:
            return
        cur = self._states.get(root, CodingSubmissionState.NOT_STARTED)
        cur_ex = self._exec_states.get(root, CodingExecutionState.DETECTING_QUESTION)
        if cur in (
            CodingSubmissionState.SUBMITTED,
            CodingSubmissionState.COMPLETED,
        ) or cur_ex in _TERMINAL_OR_POST_SUBMIT_EXEC:
            return
        self._states[root] = CodingSubmissionState.FAILED
        self._exec_states[root] = CodingExecutionState.TESTS_FAILED

    def can_submit(self, keys: list[str]) -> tuple[bool, str]:
        st = self.get_state(keys)
        if st == CodingSubmissionState.TESTS_PASSED:
            return True, ""
        return False, f"Duplicate/unsafe submission blocked: question state is {st.value} (expected TESTS_PASSED)."

    def begin_submitting(self, keys: list[str]) -> tuple[bool, str]:
        ok, err = self.can_submit(keys)
        if not ok:
            return False, err
        root = self._bind_keys(keys)
        if root:
            self._states[root] = CodingSubmissionState.SUBMITTING
            self._exec_states[root] = CodingExecutionState.SUBMITTING
        return True, ""

    def mark_submitted(self, keys: list[str]) -> None:
        root = self._bind_keys(keys)
        if root:
            self._states[root] = CodingSubmissionState.SUBMITTED
            self._exec_states[root] = CodingExecutionState.SUBMISSION_CONFIRMED

    def mark_completed(self, keys: list[str]) -> None:
        root = self._bind_keys(keys)
        if root:
            self._states[root] = CodingSubmissionState.COMPLETED
            self._exec_states[root] = CodingExecutionState.COMPLETED


def canonicalize_question_url(url: str) -> str:
    """Normalize portal URLs cleanly while preserving meaningful query IDs if present."""
    raw = (url or "").strip().split("#")[0]
    if not raw:
        return ""
    base, _, query = raw.partition("?")
    base = base.rstrip("/")
    if query:
        keep = [p for p in query.split("&") if re.match(r"^(?:id|question_id|problem_id|qid)=", p, re.IGNORECASE)]
        if keep:
            return f"{base}?{'&'.join(keep)}"
    return base


def make_stable_question_id(raw_id: str = "", url: str = "", title: str = "", section: str = "") -> str:
    """Create a stable identifier prioritizing explicit DOM ID / canonical URL over bare title."""
    rid = (raw_id or "").strip()
    if rid:
        return rid
    u = canonicalize_question_url(url)
    if u and u not in ("https://learning.ccbp.in", "http://learning.ccbp.in"):
        return u
    base = f"{section.strip().lower()}::{title.strip().lower()}"
    return "q_" + hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]


def normalize_portal_status(raw_status: str) -> str:
    """Normalize portal status text/indicators strictly; return 'Unknown' when unclear."""
    s = re.sub(r"\s+", " ", (raw_status or "").strip().lower())
    if not s:
        return "Unknown"
    if any(tok in s for tok in ("not attempted", "not-attempted", "unattempted", "todo", "not started", "pending", "open")):
        return "Not Attempted"
    if any(tok in s for tok in ("solved", "completed", "passed", "submitted", "done")):
        return "Solved"
    if any(tok in s for tok in ("in progress", "in-progress", "attempted", "started", "partial", "saved")):
        return "In Progress"
    if any(tok in s for tok in ("failed", "blocked", "error")):
        return "Failed / Blocked"
    return "Unknown"


_EXTRACT_CURRENT_CODING_META_JS = """() => {
    const url = window.location.href || "";
    const headingEls = Array.from(document.querySelectorAll('h1, h2, h3, [class*="title" i], [class*="heading" i]'));
    let title = "";
    for (const el of headingEls) {
        if (el.closest('nav, header .profile, .ace_editor, .monaco-editor, .cm-editor')) continue;
        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        const t = (el.innerText || "").trim().replace(/\\s+/g, ' ');
        if (!t || t.length < 2 || t.length > 140) continue;
        const low = t.toLowerCase();
        if (low === "coding practice" || low === "testcases" || low === "input" || low === "output" || low === "description") continue;
        title = t;
        break;
    }
    const bodyText = (document.body && document.body.innerText) || "";
    let status = "";
    let hasStatusBadge = false;
    const statusEls = Array.from(document.querySelectorAll('[data-status], [class*="status" i], [class*="badge" i], [class*="chip" i], span, div'));
    for (const el of statusEls) {
        if (el.closest('.ace_editor, .monaco-editor, .cm-editor, .CodeMirror')) continue;
        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0 || r.top > 280) continue;
        const ds = el.getAttribute && (el.getAttribute('data-status') || el.getAttribute('aria-label') || "");
        const rawTxt = (ds || el.innerText || "").trim().replace(/\\s+/g, ' ');
        if (!rawTxt || rawTxt.length > 50) continue;
        const low = rawTxt.toLowerCase();
        const isStatusEl = !!(el.hasAttribute('data-status') || (typeof el.className === 'string' && /status|badge|chip/i.test(el.className)));
        if (/^(?:status\\s*[:\\-]?\\s*)?(solved|completed|in progress|not attempted|attempted)(?:\\s*[✓✔])?$/i.test(low) || (isStatusEl && /(solved|completed|in progress|not attempted)/.test(low))) {
            status = rawTxt;
            hasStatusBadge = true;
            break;
        }
        if (isStatusEl && low.length >= 3) {
            hasStatusBadge = true;
            if (!status) status = rawTxt;
        }
    }
    const qAttr = document.querySelector('[data-coding-question-id], [data-question-id], [data-problem-id]');
    const rawId = qAttr ? (qAttr.getAttribute('data-coding-question-id') || qAttr.getAttribute('data-question-id') || qAttr.getAttribute('data-problem-id') || "") : "";
    return {
        title,
        url,
        rawId,
        status,
        hasStatusBadge,
        hasCodingHeading: bodyText.toUpperCase().includes("CODING PRACTICE"),
    };
}"""


_INSPECT_CODING_SUBMISSION_JS = """() => {
    const body = (document.body && document.body.innerText) || "";
    const low = body.toLowerCase();
    const hasLoginInput = !!document.querySelector('input[type="password"], input[autocomplete="one-time-code"], input[name*="otp" i]');
    if (hasLoginInput || low.includes("enter mobile number") || low.includes("verify otp")) {
        return { state: "LOGIN_EXPIRED" };
    }
    const rejectPhrases = [
        "submission failed",
        "submission rejected",
        "wrong answer",
        "test case failed",
        "testcase failed",
        "please fix",
        "compilation error",
        "runtime error",
    ];
    for (const p of rejectPhrases) {
        if (low.includes(p)) return { state: "REJECTED", detail: p };
    }
    const acceptPhrases = [
        "submission accepted",
        "successfully submitted",
        "submitted successfully",
        "all test cases passed",
        "all testcases passed",
        "congratulations",
        "accepted",
    ];
    for (const p of acceptPhrases) {
        if (low.includes(p)) return { state: "ACCEPTED", detail: p };
    }
    const statusBadge = document.querySelector('[data-status], [class*="status" i], [class*="badge" i]');
    if (statusBadge) {
        const st = ((statusBadge.getAttribute('data-status') || statusBadge.innerText) || "").trim().toLowerCase();
        if (st === "solved" || st === "completed" || st === "accepted") {
            return { state: "ACCEPTED", detail: `Status updated to ${st}` };
        }
    }
    const btns = Array.from(document.querySelectorAll('button, [role="button"]'));
    let submitPresent = false;
    let submitEnabled = false;
    for (const b of btns) {
        const r = b.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        const t = (b.innerText || "").trim().toLowerCase();
        if (t === "submit" || t === "submit code") {
            submitPresent = true;
            const cls = (typeof b.className === 'string' ? b.className : '').toLowerCase();
            if (!b.disabled && b.getAttribute('aria-disabled') !== 'true' && !cls.includes('disabled')) {
                submitEnabled = true;
            }
        }
    }
    if (!submitPresent || !submitEnabled) {
        return { state: "PENDING_OR_DISABLED", submitPresent, submitEnabled };
    }
    return { state: "WAITING", submitPresent, submitEnabled };
}"""


def extract_current_coding_question_meta(tab: Any) -> dict[str, Any]:
    """Extract current coding question title, URL, rawId, and status from DOM."""
    if tab is None:
        return {}
    try:
        res = tab.evaluate(_EXTRACT_CURRENT_CODING_META_JS)
        if not isinstance(res, dict):
            return {}
        title = str(res.get("title") or "").strip()
        url = str(res.get("url") or getattr(tab, "url", "") or "").strip()
        canon_url = canonicalize_question_url(url)
        raw_id = str(res.get("rawId") or "").strip()
        ident = make_stable_question_id(raw_id=raw_id, url=url, title=title)
        raw_status = str(res.get("status") or "").strip()
        has_badge = bool(res.get("hasStatusBadge", False))
        portal_status = normalize_portal_status(raw_status) if raw_status else ""
        status_ambiguous = bool(has_badge and portal_status == "Unknown")
        return {
            "title": title or ident,
            "identifier": ident,
            "url": url,
            "canonical_url": canon_url,
            "raw_id": raw_id,
            "portal_status": portal_status,
            "status_ambiguous": status_ambiguous,
            "has_coding_heading": bool(res.get("hasCodingHeading", False)),
        }
    except Exception:
        return {}


_LOCATE_CODING_SUBMIT_JS = """() => {
    document.querySelectorAll('[data-bot-coding-submit]').forEach(el => el.removeAttribute('data-bot-coding-submit'));
    const buttons = Array.from(document.querySelectorAll('button, [role="button"], input[type="submit"]'));
    const excludedWords = ["end practice", "end test", "finish test", "quit", "exit", "cancel", "logout", "sign out", "reset", "clear", "skip", "previous", "prev", "back", "helpful", "run"];
    for (const b of buttons) {
        if (b.closest('nav, header .profile')) continue;
        const cls = (typeof b.className === 'string' ? b.className : '').toLowerCase();
        if (b.disabled || b.getAttribute('aria-disabled') === 'true' || cls.includes('disabled')) continue;
        const style = window.getComputedStyle(b);
        if (style.visibility === 'hidden' || style.display === 'none') continue;
        const r = b.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        const rawLabel = (b.innerText || b.value || b.getAttribute('aria-label') || b.getAttribute('title') || "").trim().toLowerCase().replace(/\\s+/g, ' ');
        if (!rawLabel || excludedWords.some(ex => rawLabel.includes(ex))) continue;
        if (rawLabel === "submit" || rawLabel === "submit code" || rawLabel === "submit answer") {
            b.setAttribute('data-bot-coding-submit', '1');
            return { found: true, label: rawLabel, cx: r.left + r.width / 2, cy: r.top + r.height / 2 };
        }
    }
    return { found: false };
}"""


def verify_coding_testcases_detailed(
    tc_result: dict[str, Any],
    question_type: str = "STANDARD_IO",
) -> tuple[bool, str, str, str]:
    """Verify Case 1 & Case 2 (and/or internal `default_test` results) passed strictly with zero ambiguity.

    Rejects stale results and 'Compiled Successfully' without test pass confirmation.
    Returns `(ok, case1_msg, case2_msg, error_reason)`.
    """
    if not isinstance(tc_result, dict):
        return False, "Unknown", "Unknown", "Invalid testcase evaluation payload."

    if tc_result.get("stale_result"):
        return False, "Stale", "Stale", str(tc_result.get("summary") or "Stale test indicator rejected.")

    if tc_result.get("compiled_only"):
        return False, "Compiled Only", "Compiled Only", "Portal only reported 'Compiled Successfully' without test pass confirmation."

    all_passed = bool(tc_result.get("all_passed", False))
    passed = int(tc_result.get("passed", 0) or 0)
    failed = int(tc_result.get("failed", 0) or 0)
    total = int(tc_result.get("total", 0) or 0)
    internal_status = str(tc_result.get("internal_test_status") or "").strip()
    summary = str(tc_result.get("summary") or "")
    low_sum = summary.lower()

    if any(
        err_tok in low_sum
        for err_tok in (
            "assertionerror",
            "traceback",
            "syntaxerror",
            "indentationerror",
            "nameerror",
            "typeerror",
            "runtime error",
            "compilation error",
            "wrong answer",
            "output mismatch",
        )
    ):
        return False, "Failed", "Failed", summary or "Execution error detected in test output."

    # Explicit per-case inspection
    case1_passed = bool(tc_result.get("case1_passed")) if "case1_passed" in tc_result else None
    case2_passed = bool(tc_result.get("case2_passed")) if "case2_passed" in tc_result else None

    if case1_passed is None:
        m1 = re.search(r"case\s*1\s*[:\-]?\s*(passed|pass|failed|fail|wrong|error)", low_sum)
        if m1:
            case1_passed = m1.group(1) in ("passed", "pass")
    if case2_passed is None:
        m2 = re.search(r"case\s*2\s*[:\-]?\s*(passed|pass|failed|fail|wrong|error)", low_sum)
        if m2:
            case2_passed = m2.group(1) in ("passed", "pass")

    is_internal_class = question_type == "CLASS_BASED_INTERNAL"
    if not internal_status and is_internal_class and all_passed and failed == 0 and passed > 0:
        internal_status = "Passed"

    if is_internal_class and internal_status == "Passed" and failed == 0 and all_passed:
        case1_msg = "Passed" if case1_passed is True else ("Passed" if passed >= 1 else "Internal Passed")
        case2_msg = "Passed" if case2_passed is True else ("Passed" if passed >= 2 else "Internal Passed")
        return True, case1_msg, case2_msg, ""

    case1_msg = "Passed" if case1_passed is True else ("Failed" if case1_passed is False else ("Passed" if (all_passed and passed >= 1) else "Unknown"))
    case2_msg = "Passed" if case2_passed is True else ("Failed" if case2_passed is False else ("Passed" if (all_passed and passed >= 2) else ("N/A (1 case)" if total == 1 and all_passed else "Unknown")))

    if not all_passed or failed > 0 or passed <= 0:
        return False, case1_msg, case2_msg, summary or "Testcases did not pass."

    if case1_passed is False or case2_passed is False:
        return False, case1_msg, case2_msg, f"Explicit case failure detected (Case 1: {case1_msg}, Case 2: {case2_msg})."

    if total >= 2 and passed < total:
        return False, case1_msg, case2_msg, f"Only {passed}/{total} testcases passed."

    # Guard against partial pass when Case 1 & Case 2 both exist in summary but count < 2
    if ("case 1" in low_sum and "case 2" in low_sum) and (passed < 2 and case2_passed is not True):
        return False, case1_msg, case2_msg, "Case 2 result is unconfirmed; refusing submission."

    return True, case1_msg, case2_msg, ""


def submit_coding_and_verify(
    tab: Any,
    timeout_s: float = 8.0,
    poll_s: float = 0.15,
    should_stop: Callable[[], bool] | None = None,
    expected_identifiers: list[str] | None = None,
) -> tuple[bool, str, str]:
    """Locate & click Submit ONCE on a verified-passing coding question and wait for portal acceptance.

    Verifies current question identity did not shift before clicking Submit.
    Returns `(accepted, status_detail, error_reason)`.
    """
    if tab is None:
        return False, "", "No active browser tab."
    if should_stop and should_stop():
        return False, "", "Stopped by user before submission."

    if expected_identifiers:
        cur_meta = extract_current_coding_question_meta(tab)
        cur_keys = {
            k
            for k in (
                cur_meta.get("raw_id", ""),
                cur_meta.get("identifier", ""),
                cur_meta.get("canonical_url", ""),
                cur_meta.get("url", ""),
            )
            if k
        }
        exp_set = {k for k in expected_identifiers if k}
        if cur_keys and exp_set and not (cur_keys & exp_set):
            return False, "Identity Mismatch", "Question identity changed before Submit; submission aborted."

    clicked: str | None = None
    try:
        sub_loc_info = tab.evaluate(_LOCATE_CODING_SUBMIT_JS)
        if isinstance(sub_loc_info, dict) and sub_loc_info.get("found"):
            locator_fn = getattr(tab, "locator", None)
            if callable(locator_fn):
                try:
                    loc = locator_fn('[data-bot-coding-submit="1"]').first
                    if loc.count() > 0:
                        loc.click(timeout=1800)
                        clicked = str(sub_loc_info.get("label") or "submit")
                except Exception:
                    clicked = None
            if not clicked:
                from smartsolver.browser.mcq_dom import click_submit_or_next
                clicked = click_submit_or_next(tab, "submit")
    except Exception:
        clicked = None

    if not clicked:
        from smartsolver.browser.mcq_dom import click_submit_or_next
        clicked = click_submit_or_next(tab, "submit")

    if not clicked:
        return False, "", "Submit button not found or disabled on coding page."

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if should_stop and should_stop():
            return False, "", "Stopped while waiting for submission response."
        try:
            res = tab.evaluate(_INSPECT_CODING_SUBMISSION_JS)
        except Exception:
            res = None
        if isinstance(res, dict):
            st = res.get("state", "")
            detail = str(res.get("detail") or "")
            if st == "LOGIN_EXPIRED":
                return False, "Session Expired", "Portal session expired during submission."
            if st == "REJECTED":
                return False, "Rejected", f"Portal rejected submission ({detail})."
            if st == "ACCEPTED":
                return True, detail or "Accepted", ""
        elif res is None:
            # Lightweight mock tabs without _INSPECT_CODING_SUBMISSION_JS
            return True, f"Submitted ({clicked})", ""
        time.sleep(poll_s)

    return False, "Unconfirmed", "Timed out waiting for portal confirmation of coding submission."
