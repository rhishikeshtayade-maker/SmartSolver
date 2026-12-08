"""Application state models, worker commands, and log sanitization."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
import re
from typing import Any


class ConnectionState(str, Enum):
    DISCONNECTED = "Disconnected"
    CONNECTING = "Connecting"
    CONNECTED = "Connected"
    ERROR = "Error"
    BLOCKED = "Blocked"
    DISABLED = "Disabled"


class TypingMode(str, Enum):
    FAST = "Fast Keyboard Engine"
    LIVE = "Live Human Typing"


class SolverMode(str, Enum):
    IDLE = "Idle"
    SINGLE = "Single Solve"
    AUTOPILOT = "Auto-Pilot"


class McqMode(str, Enum):
    SINGLE = "Single MCQ"
    AUTO = "Auto MCQ"


class AnswerSafetyMode(str, Enum):
    AUTOMATIC = "Automatic Mode"
    REVIEW = "Review Mode"


class ExecutionStatus(str, Enum):
    IDLE = "IDLE"
    ANALYZING = "ANALYZING"
    ANSWER_SELECTED = "ANSWER SELECTED"
    SUBMITTING = "SUBMITTING"
    WAITING_FOR_NEXT = "WAITING FOR NEXT QUESTION"
    ANALYZING_NEXT = "ANALYZING NEXT QUESTION"
    COMPLETED = "COMPLETED"
    STOPPED = "STOPPED"
    ERROR = "ERROR"


class PageType(str, Enum):
    UNKNOWN = "Unknown Page"
    LOGIN = "Login Page"
    PORTAL_DASHBOARD = "Portal Dashboard"
    MCQ_PRACTICE = "MCQ Practice"
    CODING_PRACTICE = "Coding Practice"
    PRACTICE_COMPLETED = "Practice Completed"


class CommandType(str, Enum):
    LAUNCH_BROWSER = "launch_browser"
    CLOSE_BROWSER = "close_browser"
    REFRESH_PORTAL_STATUS = "refresh_portal_status"
    SET_MCQ_MODE = "set_mcq_mode"
    TOGGLE_MCQ_MODE = "toggle_mcq_mode"
    SET_ANSWER_SAFETY_MODE = "set_answer_safety_mode"
    SINGLE_SOLVE = "single_solve"
    SOLVE_MCQ = "solve_mcq"
    START_AUTO_MCQ = "start_auto_mcq"
    TOGGLE_AUTO_MCQ = "toggle_auto_mcq"
    STOP_AUTO_MCQ = "stop_auto_mcq"
    STOP_ALL_AUTOMATION = "stop_all_automation"
    SOLVE_CODING = "solve_coding"
    START_CODING_AUTOMATION = "start_coding_automation"
    STOP_CODING_AUTOMATION = "stop_coding_automation"
    TOGGLE_CODING_AUTOMATION = "toggle_coding_automation"
    CONFIRM_SUBMIT = "confirm_submit"
    TOGGLE_AUTOPILOT = "toggle_autopilot"
    TOGGLE_TYPING = "toggle_typing"
    UPDATE_API_KEY = "update_api_key"
    UPDATE_SETTINGS = "update_settings"
    CONFIGURE_BACKEND = "configure_backend"
    STUDENT_REGISTER = "student_register"
    STUDENT_LOGIN = "student_login"
    STUDENT_LOGOUT = "student_logout"
    SUBMIT_UPI_PAYMENT = "submit_upi_payment"
    REQUEST_ID_CHANGE = "request_id_change"
    REFRESH_ACCESS_STATUS = "refresh_access_status"
    SEND_BUG_REPORT = "send_bug_report"
    SHUTDOWN = "shutdown"


@dataclass(frozen=True)
class WorkerCommand:
    """Command enqueued from the UI or hotkey layer to the worker thread."""

    command: CommandType
    payload: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class LogEntry:
    """Structured log entry displayed in the UI activity log."""

    timestamp: str
    level: str  # "INFO", "SUCCESS", "WARNING", "ERROR"
    source: str
    message: str


@dataclass(frozen=True)
class AppState:
    """Immutable snapshot of application status pushed from worker to UI."""

    user_name: str = "Demo User"
    real_portal_name: str = "Waiting for Portal Login..."
    machine_id: str = "LOCAL-MOCK-ID"
    browser_state: ConnectionState = ConnectionState.DISCONNECTED
    browser_channel: str = "chrome"
    portal_state: str = "DISCONNECTED"
    page_type: PageType = PageType.UNKNOWN
    logged_in: bool = False
    active_url: str = "https://learning.ccbp.in/"
    gemini_state: ConnectionState = ConnectionState.DISCONNECTED
    active_model: str = "gemini-2.5-flash"
    has_api_key: bool = False
    cloud_state: ConnectionState = ConnectionState.DISABLED
    cloud_endpoint: str = ""
    build_mode: str = "dev"
    enforce_remote_access: bool = False
    dry_run: bool = False
    device_identity_valid: bool = True
    device_identity_error: str = ""
    backend_url: str = ""
    student_authenticated: bool = False
    student_email: str = ""
    nxtwave_student_id: str = ""
    pending_nxtwave_student_id: str = ""
    portal_nxtwave_id: str = ""
    portal_id_verified: bool = False
    portal_id_status: str = "Not detected"
    subscription_status: str = "unauthenticated"  # active | pending_payment | expired | revoked | suspended | unauthenticated | not_registered
    payment_status: str = "none"  # none | pending | approved | rejected | verified
    latest_upi_txn_ref: str = ""
    subscription_expiry: str = ""
    subscription_remaining_days: int = 0
    registered_device_id: str = ""
    registered_device_label: str = ""
    feature_permissions: dict[str, bool] = field(
        default_factory=lambda: {"single_mcq": True, "auto_mcq": True, "single_coding": True}
    )
    access_block_reason: str = ""
    solver_mode: SolverMode = SolverMode.IDLE
    mcq_mode: McqMode = McqMode.SINGLE
    answer_safety_mode: AnswerSafetyMode = AnswerSafetyMode.AUTOMATIC
    execution_status: ExecutionStatus = ExecutionStatus.IDLE
    current_operation: str = "Idle"
    current_operation_id: str = ""
    active_workflow_kind: str = ""  # "MCQ" | "CODING" | ""
    failure_stage: str = ""
    auto_mcq_running: bool = False
    coding_automation_running: bool = False
    autopilot_running: bool = False
    coding_status_label: str = "Idle"  # Idle | Running | Stopping | Completed | Paused | Error
    coding_operation: str = "Idle"
    coding_execution_state: str = "IDLE"
    coding_case1_status: str = "—"
    coding_case2_status: str = "—"
    coding_internal_test_status: str = ""
    current_coding_question_title: str = "—"
    typing_mode: TypingMode = TypingMode.FAST
    pending_submit: bool = False
    pending_submit_kind: str = ""  # "MCQ" | "CODING" | ""
    solved_count: int = 0
    mcq_solved_count: int = 0
    coding_solved_count: int = 0
    lifetime_solved_count: int = 0
    verified_submissions_count: int = 0
    failed_operations_count: int = 0
    max_questions_limit: int = -1  # -1 means unlimited
    current_question_id: str = "—"
    current_question_number: str = "—"
    last_question_type: str = "None"
    # Separate MCQ feedback fields
    mcq_selection_result: str = "None"
    mcq_submission_result: str = "None"
    mcq_reasoning_summary: str = ""
    mcq_confidence: float = 0.0
    mcq_needs_manual_review: bool = False
    mcq_error_reason: str = ""
    mcq_diagnostics: dict[str, Any] = field(default_factory=dict)
    # Separate Coding feedback fields
    coding_generation_result: str = "None"
    coding_editor_result: str = "None"
    coding_testcase_result: str = "No run yet"
    coding_submission_result: str = "None"
    coding_error_reason: str = ""
    # Legacy/summary fields
    last_selection_result: str = "None"
    last_submission_result: str = "None"
    last_error_reason: str = ""
    last_stop_reason: str = ""
    last_testcase_summary: str = "No run yet"
    last_attempt: str = "0 / 3"

    def clone_with(self, **changes: object) -> AppState:
        return replace(self, **changes)


_SECRET_PATTERNS = (
    re.compile(r"(AIza[0-9A-Za-z\-_]{10,})"),
    re.compile(r"([?&]key=)([^&\s]+)", re.IGNORECASE),
    re.compile(r"(Bearer\s+)([A-Za-z0-9._\-]+)", re.IGNORECASE),
)


def sanitize_log_message(message: str) -> str:
    """Redact API keys, query key parameters, and bearer tokens from log strings."""
    cleaned = message
    cleaned = _SECRET_PATTERNS[0].sub("[REDACTED_API_KEY]", cleaned)
    cleaned = _SECRET_PATTERNS[1].sub(r"\1[REDACTED]", cleaned)
    cleaned = _SECRET_PATTERNS[2].sub(r"\1[REDACTED]", cleaned)
    return cleaned


def make_log_entry(level: str, source: str, message: str) -> LogEntry:
    return LogEntry(
        timestamp=datetime.now().strftime("%H:%M:%S"),
        level=level.upper(),
        source=source,
        message=sanitize_log_message(message),
    )
