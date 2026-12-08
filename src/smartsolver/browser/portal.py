"""Browser lifecycle, active tab selection, portal identity, and page-mode detection.

Reconstructed from `bot.pyc` (`get_active_tab` L414, `scrape_real_portal_identity` L426,
`detect_page_mode` L445, `main` browser launch L1569-1586).
All synchronous Playwright calls must run on the dedicated `BotWorkerThread`.
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib.util
import os
from pathlib import Path
import re
import shutil
from typing import Any
from urllib.parse import urlparse

from smartsolver.state import PageType


DEFAULT_PORTAL_URL = "https://learning.ccbp.in/"
CCBP_PORTAL_HOSTS = ("learning.ccbp.in", "accounts.ccbp.in", "portal.ccbp.in")

_SCRAPE_IDENTITY_JS = """() => {
    // Strictly inspect trusted header/profile/nav DOM chrome; never scan question bodies to prevent ID spoofing.
    const profileEls = document.querySelectorAll('[class*="ProfileContainer"], [class*="profileContainer"], [class*="Profile"], header *, nav *, [class*="Header"] *');
    const seenIds = new Set();
    let bestLabel = "";
    for (const el of profileEls) {
        if (el.closest('main, [class*="question" i], [class*="problem" i], .ace_editor, .monaco-editor, .cm-editor')) continue;
        const t = (el.innerText || "").trim().replace(/\\s+/g, ' ');
        if (!t || t.length < 4 || t.length > 90) continue;
        const pipeMatch = t.match(/([A-Za-z0-9_.\\- ]+\\s*\\|\\s*ID\\s*:\\s*[A-Za-z0-9_-]{3,64})/i);
        if (pipeMatch && pipeMatch[1]) {
            const mId = pipeMatch[1].match(/ID\\s*:\\s*([A-Za-z0-9_-]{3,64})/i);
            if (mId && mId[1]) seenIds.add(mId[1].trim().toUpperCase());
            if (!bestLabel) bestLabel = pipeMatch[1].trim();
            continue;
        }
        const idMatch = t.match(/^(?:[A-Z]{1,3}\\s+)?([A-Za-z][A-Za-z0-9_.\\- ]{1,40}?)\\s*ID\\s*:\\s*([A-Za-z0-9_-]{3,64})/i);
        if (idMatch && idMatch[2]) {
            seenIds.add(idMatch[2].trim().toUpperCase());
            const name = (idMatch[1] || "").trim();
            const uid = idMatch[2].trim();
            if (!bestLabel) bestLabel = name ? `${name} | ID: ${uid}` : `ID: ${uid}`;
        }
    }
    if (seenIds.size > 1) {
        return `AMBIGUOUS_ID:${Array.from(seenIds).join(",")}`;
    }
    return bestLabel;
}"""

_INSPECT_PORTAL_AUTH_JS = """() => {
    const url = (window.location.href || "").toLowerCase();
    const bodyText = ((document.body && document.body.innerText) || "").toLowerCase();
    const hasLoginInput = !!document.querySelector('input[type="password"], input[autocomplete="one-time-code"], input[name*="otp" i], input[placeholder*="mobile" i], input[placeholder*="otp" i]');
    const loginText = bodyText.includes("enter mobile number") || bodyText.includes("verify otp") || bodyText.includes("sign in to") || bodyText.includes("login to");
    const hasProfile = !!document.querySelector('[class*="ProfileContainer"], [class*="profileContainer"], [class*="ProfileImage"], [aria-label*="profile" i], [aria-label*="logout" i]');
    const hasPortalControls = !!document.querySelector('[aria-label="Add Bookmark"], [aria-label="Open Question"], .ace_editor, .monaco-editor, .cm-editor, [role="radio"], [role="checkbox"], input[type="radio"], input[type="checkbox"]');
    const hasCompletion = ["practice completed", "all questions completed", "you have completed", "quiz completed", "assessment completed", "scorecard", "your score"].some(p => bodyText.includes(p));
    const hasPracticeAction = Array.from(document.querySelectorAll('button, [role="button"]')).some(b => {
        const r = b.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) return false;
        const t = (b.innerText || "").trim().toLowerCase();
        return t === "submit" || t === "submit answer" || t === "run" || t === "save & next" || t === "check";
    });
    const hasMcqOptions = document.querySelectorAll('[role="radio"], [role="checkbox"], input[type="radio"], input[type="checkbox"]').length >= 2;
    const hasSubmitBtn = Array.from(document.querySelectorAll('button, [role="button"]')).some(b => {
        const r = b.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) return false;
        const t = (b.innerText || "").trim().toLowerCase();
        return t === "submit" || t === "submit answer" || t === "save & next" || t === "check";
    });
    const isDashboard = url.includes("learning.ccbp.in") && (hasProfile || !!document.querySelector('[aria-label="Open Question"], [aria-label="Add Bookmark"]')) && !hasPracticeAction && !hasMcqOptions && !hasCompletion;
    return {
        url,
        hasLoginInput,
        loginText,
        hasProfile,
        hasPortalControls,
        hasCompletion,
        hasPracticeAction,
        hasMcqOptions,
        hasSubmitBtn,
        isDashboard,
        isAccountsHost: url.includes("accounts.ccbp.in") || url.includes("/login"),
    };
}"""

_DETECT_PAGE_TYPE_JS = """() => {
    const url = (window.location.href || "").toLowerCase();
    const bodyText = ((document.body && document.body.innerText) || "").toUpperCase();
    const bodyLower = bodyText.toLowerCase();

    const hasLoginInput = !!document.querySelector('input[type="password"], input[autocomplete="one-time-code"], input[name*="otp" i], input[placeholder*="mobile" i], input[placeholder*="otp" i]');
    const loginText = bodyLower.includes("enter mobile number") || bodyLower.includes("verify otp") || bodyLower.includes("sign in to");
    if (hasLoginInput || loginText || url.includes("accounts.ccbp.in") || url.includes("/login")) {
        const hasProfile = !!document.querySelector('[class*="ProfileContainer"], [class*="profileContainer"]');
        if (!hasProfile || hasLoginInput) return "LOGIN";
    }

    const completionPhrases = [
        "practice completed",
        "all questions completed",
        "you have completed",
        "quiz completed",
        "assessment completed",
        "scorecard",
        "your score"
    ];
    if (completionPhrases.some(p => bodyLower.includes(p))) return "PRACTICE_COMPLETED";

    const isExplicitMcqHeader = bodyText.includes("MCQ PRACTICE");
    const isExplicitCodingHeader = bodyText.includes("CODING PRACTICE");
    const allClickables = Array.from(document.querySelectorAll('button, [role="button"]'));
    const hasRunBtn = allClickables.some(b => {
        const r = b.getBoundingClientRect();
        if (r.width < 20 || r.height < 15) return false;
        const t = (b.innerText || "").trim().toLowerCase();
        return t === "run" || t === "run code" || t === "test";
    });
    const hasSubmitBtn = allClickables.some(b => {
        const r = b.getBoundingClientRect();
        if (r.width < 20 || r.height < 15) return false;
        const t = (b.innerText || "").trim().toLowerCase();
        return t === "submit" || t === "submit answer" || t === "save & next" || t === "check";
    });
    const hasTestcases = bodyText.includes("TESTCASES") || bodyText.includes("TESTCASE") || (bodyText.includes("PASSED") && bodyText.includes("FAILED"));
    const editors = Array.from(document.querySelectorAll('.ace_editor, .monaco-editor, .CodeMirror, .cm-editor')).filter(el => {
        const r = el.getBoundingClientRect(); return r.width > 80 && r.height > 60;
    });
    let hasWritableEditor = false;
    for (const ed of editors) {
        let ro = false;
        try {
            const aceInst = (ed.env && ed.env.editor) || (window.ace && window.ace.edit(ed));
            if (aceInst && typeof aceInst.getReadOnly === 'function' && aceInst.getReadOnly() === true) ro = true;
        } catch (e) {}
        if (!ro) hasWritableEditor = true;
    }

    if (isExplicitCodingHeader || hasRunBtn || hasTestcases || hasWritableEditor) {
        if (!isExplicitMcqHeader) return "CODING_PRACTICE";
    }

    const hasMcqInputs = document.querySelectorAll('[role="radio"], [role="checkbox"], input[type="radio"], input[type="checkbox"]').length >= 2;
    const hasBlankInputs = Array.from(document.querySelectorAll('input[type="text"], input:not([type]), textarea')).some(inp => {
        if (inp.closest('.ace_editor, .monaco-editor, .CodeMirror, .cm-editor, nav, header')) return false;
        const r = inp.getBoundingClientRect();
        return r.width > 20 && r.height > 12;
    });
    if (isExplicitMcqHeader || ((hasMcqInputs || hasBlankInputs) && hasSubmitBtn)) {
        return "MCQ_PRACTICE";
    }

    const hasProfile = !!document.querySelector('[class*="ProfileContainer"], [class*="profileContainer"], [aria-label="Open Question"], [aria-label="Add Bookmark"]');
    if (hasProfile || url.includes("learning.ccbp.in/course") || url.includes("learning.ccbp.in")) {
        return "PORTAL_DASHBOARD";
    }
    return "UNKNOWN";
}"""

_DETECT_PAGE_MODE_JS = """() => {
    const bodyText = (document.body.innerText || "").toUpperCase();
    const isExplicitMcqHeader = bodyText.includes("MCQ PRACTICE");
    const isExplicitCodingHeader = bodyText.includes("CODING PRACTICE");
    const allClickables = Array.from(document.querySelectorAll('button, [role="button"], a, div, span'));
    const hasRunBtn = allClickables.some(b => {
        if (b.children.length > 2) return false;
        const r = b.getBoundingClientRect();
        if (r.width < 25 || r.height < 15) return false;
        const t = (b.innerText || "").trim().toLowerCase();
        return t === "run" || t === "run code" || t === "test";
    });
    const hasTestcases = bodyText.includes("TESTCASES") || bodyText.includes("TESTCASE") || (bodyText.includes("PASSED") && bodyText.includes("FAILED"));
    const editors = Array.from(document.querySelectorAll('.ace_editor, .monaco-editor, .CodeMirror, .cm-editor')).filter(el => {
        const r = el.getBoundingClientRect(); return r.width > 80 && r.height > 60;
    });
    if (isExplicitMcqHeader) return "MCQ";
    if (hasRunBtn || hasTestcases || isExplicitCodingHeader) return "CODING";
    if (editors.length === 0) return "MCQ";
    let isReadOnlyEditor = false;
    for (const ed of editors) {
        try {
            const aceInst = (ed.env && ed.env.editor) || (window.ace && window.ace.edit(ed));
            if (aceInst && typeof aceInst.getReadOnly === 'function' && aceInst.getReadOnly() === true) { isReadOnlyEditor = true; }
        } catch (e) {}
    }
    if (isReadOnlyEditor) return "MCQ";
    return "CODING";
}"""


@dataclass
class PortalStatus:
    connected: bool
    logged_in: bool
    portal_identity: str
    active_url: str
    channel: str
    portal_state: str = "DISCONNECTED"  # DISCONNECTED | LOGIN_PAGE | AUTHENTICATED | PRACTICE_ACTIVE | PRACTICE_COMPLETED
    page_type: PageType = PageType.UNKNOWN
    error: str = ""
    nxtwave_id: str = ""
    identity_ambiguous: bool = False


def extract_portal_nxtwave_id(portal_identity: str) -> tuple[str, bool]:
    """Extract normalized NxtWave Student ID and ambiguity flag from scraped portal header text."""
    raw = (portal_identity or "").strip()
    if not raw:
        return "", False
    if raw.startswith("AMBIGUOUS_ID:"):
        return "", True
    matches = {
        m.strip().upper()
        for m in re.findall(r"\bID\s*:\s*([A-Za-z0-9_-]{3,64})", raw, re.IGNORECASE)
        if m.strip()
    }
    if len(matches) > 1:
        return "", True
    if len(matches) == 1:
        return next(iter(matches)), False
    return "", False


def is_ccbp_portal_url(url: str) -> bool:
    """Return True when `url` is an HTTP(S) URL belonging to a CCBP learning/portal host."""
    raw = (url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlparse(raw)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return False
    if host in CCBP_PORTAL_HOSTS or host.endswith(".ccbp.in") or host.endswith(".ccbp.tech"):
        return True
    return False


def _find_system_chromium_browser() -> str | None:
    """Check standard dynamic Windows/PATH locations for Chrome or Edge without hardcoded user paths."""
    for exe in ("chrome", "msedge", "chromium"):
        found = shutil.which(exe)
        if found:
            return found
    env_roots = [
        os.environ.get("PROGRAMFILES", ""),
        os.environ.get("PROGRAMFILES(X86)", ""),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    rel_candidates = (
        Path("Google/Chrome/Application/chrome.exe"),
        Path("Microsoft/Edge/Application/msedge.exe"),
    )
    for root in env_roots:
        if not root:
            continue
        root_path = Path(root)
        for rel in rel_candidates:
            candidate = root_path / rel
            if candidate.is_file():
                return str(candidate)
    return None


def check_browser_environment() -> tuple[bool, str]:
    """Verify Playwright package and at least one Chromium/Chrome/Edge browser are available."""
    if importlib.util.find_spec("playwright") is None:
        return (
            False,
            "Playwright is not installed. Run 'Install SmartSolver.bat' or execute: "
            "python -m pip install playwright && python -m playwright install chromium",
        )
    if _find_system_chromium_browser() is not None:
        return True, ""
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            exe = p.chromium.executable_path
            if exe and Path(exe).is_file():
                return True, ""
    except Exception as exc:
        return (
            False,
            f"Playwright browser check failed ({exc}). Run: python -m playwright install chromium",
        )
    return (
        False,
        "Chromium browser binary is missing. Run 'Install SmartSolver.bat' or execute: "
        "python -m playwright install chromium",
    )


def launch_browser_session(
    playwright_obj: Any,
    profile_dir: str,
    portal_url: str = DEFAULT_PORTAL_URL,
    channels: tuple[str | None, ...] = ("chrome", "msedge", None),
) -> tuple[Any | None, str, str]:
    """Launch a visible persistent Chromium session without automation-evasion flags.

    Returns `(context, channel_used, error_or_warning_message)`.
    """
    errors: list[str] = []
    for ch in channels:
        ch_label = ch or "chromium"
        context: Any | None = None
        try:
            kwargs: dict[str, Any] = {
                "user_data_dir": profile_dir,
                "headless": False,
                "no_viewport": True,
                "args": ["--start-maximized"],
            }
            if ch:
                kwargs["channel"] = ch
            context = playwright_obj.chromium.launch_persistent_context(**kwargs)
        except Exception as exc:
            errors.append(f"{ch_label}: {exc}")
            continue

        nav_warning = ""
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(portal_url, wait_until="domcontentloaded")
        except Exception as nav_exc:
            # Keep the open browser context so the user can still see/refresh/login
            # instead of leaking an orphaned browser process that locks `profile_dir`.
            nav_warning = f"Browser opened ({ch_label}), but portal navigation warning: {nav_exc}"
        return context, ch_label, nav_warning

    joined = " | ".join(errors) if errors else "Failed to launch Chromium browser."
    if "executable doesn't exist" in joined.lower() or "chromium" in joined.lower():
        joined = (
            f"{joined} — Install Playwright Chromium via 'Install SmartSolver.bat' "
            "or run: python -m playwright install chromium"
        )
    return None, "", joined


def close_browser_session(context: Any | None) -> None:
    """Safely close an active Playwright browser context on the worker thread."""
    if context is None:
        return
    try:
        context.close()
    except Exception:
        pass


def get_active_tab(context: Any | None) -> Any | None:
    """Reconstructed `bot.py:414` — returns the most recent visible page in `context`."""
    if context is None:
        return None
    try:
        pages = context.pages
    except Exception:
        return None
    if not pages:
        return None
    for p in reversed(pages):
        try:
            if p.evaluate("document.visibilityState === 'visible'"):
                return p
        except Exception:
            continue
    return pages[-1]


def scrape_real_portal_identity(tab: Any | None) -> str:
    """Reconstructed `bot.py:426` — extracts logged-in portal user/ID from header/body."""
    if tab is None:
        return ""
    try:
        ident = tab.evaluate(_SCRAPE_IDENTITY_JS)
        return str(ident or "").strip()
    except Exception:
        return ""


def detect_page_type(tab: Any | None) -> PageType:
    """Classify the active tab into a specific `PageType`."""
    if tab is None:
        return PageType.UNKNOWN
    try:
        raw = tab.evaluate(_DETECT_PAGE_TYPE_JS)
        mapping = {
            "LOGIN": PageType.LOGIN,
            "PORTAL_DASHBOARD": PageType.PORTAL_DASHBOARD,
            "MCQ_PRACTICE": PageType.MCQ_PRACTICE,
            "CODING_PRACTICE": PageType.CODING_PRACTICE,
            "PRACTICE_COMPLETED": PageType.PRACTICE_COMPLETED,
        }
        if isinstance(raw, str) and raw in mapping:
            return mapping[raw]
    except Exception:
        pass
    # Fallback compatibility for lightweight mock tabs that only implement _DETECT_PAGE_MODE_JS
    mode = detect_page_mode(tab)
    if mode == "CODING":
        return PageType.CODING_PRACTICE
    if mode == "MCQ":
        return PageType.MCQ_PRACTICE
    return PageType.UNKNOWN


def detect_page_mode(tab: Any | None) -> str:
    """Reconstructed `bot.py:445` — classifies the active page as `'MCQ'` or `'CODING'`."""
    if tab is None:
        return "MCQ"
    try:
        mode = tab.evaluate(_DETECT_PAGE_MODE_JS)
        return str(mode) if mode in ("MCQ", "CODING") else "MCQ"
    except Exception:
        return "MCQ"


def inspect_portal_status(context: Any | None, channel: str = "chrome") -> PortalStatus:
    """Check connection and login status using DOM evidence without bypassing auth."""
    tab = get_active_tab(context)
    if tab is None:
        return PortalStatus(
            connected=False,
            logged_in=False,
            portal_identity="Disconnected",
            active_url="",
            channel=channel,
            portal_state="DISCONNECTED",
            error="No active browser tab.",
        )
    try:
        url = str(tab.url or "")
    except Exception as exc:
        return PortalStatus(
            connected=False,
            logged_in=False,
            portal_identity="Disconnected",
            active_url="",
            channel=channel,
            portal_state="DISCONNECTED",
            error=str(exc),
        )

    ident = scrape_real_portal_identity(tab)
    auth_info: dict[str, Any] = {}
    try:
        raw = tab.evaluate(_INSPECT_PORTAL_AUTH_JS)
        if isinstance(raw, dict):
            auth_info = raw
    except Exception:
        auth_info = {}

    page_type = detect_page_type(tab)
    has_login_dom = bool(auth_info.get("hasLoginInput") or auth_info.get("loginText"))
    has_auth_dom = bool(
        ident
        or auth_info.get("hasProfile")
        or auth_info.get("hasPortalControls")
        or auth_info.get("hasPracticeAction")
        or auth_info.get("isDashboard")
    )
    is_login_page = has_login_dom or page_type == PageType.LOGIN or (bool(auth_info.get("isAccountsHost")) and not has_auth_dom)

    if is_login_page and not auth_info.get("hasPracticeAction") and not auth_info.get("hasPortalControls"):
        portal_state = "LOGIN_PAGE"
        logged_in = False
        page_type = PageType.LOGIN
    elif auth_info.get("hasCompletion") or page_type == PageType.PRACTICE_COMPLETED:
        portal_state = "PRACTICE_COMPLETED"
        logged_in = True
        page_type = PageType.PRACTICE_COMPLETED
    elif page_type in (PageType.MCQ_PRACTICE, PageType.CODING_PRACTICE) or auth_info.get("hasPracticeAction") or auth_info.get("hasPortalControls"):
        portal_state = "PRACTICE_ACTIVE"
        logged_in = True
    elif has_auth_dom:
        portal_state = "AUTHENTICATED"
        logged_in = True
    else:
        portal_state = "LOGIN_PAGE"
        logged_in = False

    portal_nxt_id, ident_ambiguous = extract_portal_nxtwave_id(ident if logged_in else "")
    display_ident = (ident if logged_in else "") or ("Authenticated Portal" if logged_in else "Waiting for Portal Login...")
    return PortalStatus(
        connected=True,
        logged_in=logged_in,
        portal_identity=display_ident,
        active_url=url,
        channel=channel,
        portal_state=portal_state,
        page_type=page_type,
        nxtwave_id=portal_nxt_id,
        identity_ambiguous=ident_ambiguous,
    )
