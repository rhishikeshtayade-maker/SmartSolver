"""Dedicated worker thread isolating all synchronous Playwright operations from the Qt UI."""

from __future__ import annotations

from pathlib import Path
import queue
import re
import threading
import time
from typing import Any, Callable

from PySide6.QtCore import QThread, Signal

from smartsolver.access_client import AccessDecision, RemoteAccessClient
from smartsolver.ai.gemini import GeminiClient
from smartsolver.browser.coding_nav import (
    CodingExecutionState,
    CodingQuestionStateTracker,
    extract_current_coding_question_meta,
)
from smartsolver.browser.mcq_dom import (
    click_submit_or_next,
    compute_question_fingerprint,
    extract_mcq_and_blanks,
    has_selected_answer,
    is_practice_completed,
    verify_submission_accepted,
    wait_and_click_submit,
    wait_for_next_question,
)
from smartsolver.browser.portal import (
    check_browser_environment,
    close_browser_session,
    detect_page_mode,
    detect_page_type,
    extract_portal_nxtwave_id,
    get_active_tab,
    inspect_portal_status,
    launch_browser_session,
    scrape_real_portal_identity,
)
from smartsolver.config import (
    SecretProtector,
    SecureStorageError,
    default_config_path,
    default_data_dir,
    default_device_identity_path,
    load_or_create_device_identity,
    student_chrome_profile_dir,
    update_config_fields,
)
from smartsolver.dry_run import (
    DRY_RUN_BANNER_TEXT,
    dry_run_scope,
    is_dry_run_active,
    tag_dry_run_target,
)
from smartsolver.solvers.coding import solve_coding_question
from smartsolver.solvers.mcq import MCQSolveResult, apply_reviewed_mcq_selection, solve_mcq_or_fill_blank
from smartsolver.state import (
    AnswerSafetyMode,
    AppState,
    CommandType,
    ConnectionState,
    ExecutionStatus,
    McqMode,
    PageType,
    SolverMode,
    TypingMode,
    WorkerCommand,
    make_log_entry,
)


class BotWorkerThread(QThread):
    """Background worker owning Playwright, GeminiClient, and solver lifecycle.

    All synchronous Playwright objects are created, used, and closed strictly on this
    single thread to satisfy greenlet thread-affinity.
    """

    state_changed = Signal(object)  # AppState
    log_emitted = Signal(object)  # LogEntry
    notification_emitted = Signal(str, str, str)  # level, title, message

    def __init__(
        self,
        initial_state: AppState | None = None,
        poll_interval_s: float = 0.25,
        use_mock_browser: bool = True,
        gemini_client: GeminiClient | None = None,
        playwright_factory: Callable[[], Any] | None = None,
        config_file: Path | None = None,
        secret_protector: SecretProtector | None = None,
        transition_timeout_s: float = 12.0,
        transition_poll_s: float = 0.25,
        access_client: RemoteAccessClient | None = None,
        revalidation_interval_s: float = 5.0,
        enforce_remote_access: bool = False,
        allow_local_http_backend: bool = False,
        dry_run: bool = False,
    ) -> None:
        super().__init__()
        self._commands: queue.Queue[WorkerCommand] = queue.Queue()
        self._state = initial_state or AppState()
        self._dry_run = bool(dry_run or self._state.dry_run)
        if self._dry_run and not self._state.dry_run:
            self._state = self._state.clone_with(dry_run=True)
        self._poll_interval_s = poll_interval_s
        self._use_mock_browser = use_mock_browser
        self._gemini = gemini_client or GeminiClient()
        self._playwright_factory = playwright_factory
        self._config_file = config_file or default_config_path()
        self._secret_protector = secret_protector
        self._transition_timeout_s = transition_timeout_s
        self._transition_poll_s = transition_poll_s
        self._access_client = access_client
        self._revalidation_interval_s = max(0.02, float(revalidation_interval_s))
        self._enforce_remote_access = bool(enforce_remote_access or self._state.enforce_remote_access)
        self._allow_local_http_backend = bool(allow_local_http_backend)
        self._last_revalidation_ts = 0.0
        self._remote_stop_reason = ""
        self._playwright_cm: Any = None
        self._playwright_obj: Any = None
        self._browser_context: Any = None
        self._active_browser_profile_dir: str = ""
        self._stop_requested = False
        self._auto_mcq_stop_requested = False
        self._auto_mcq_active = False
        self._auto_mcq_start_queued = False
        self._coding_auto_active = False
        self._coding_start_queued = False
        self._last_coding_toggle_start_ts = 0.0
        self._last_auto_mcq_toggle_ts = 0.0
        self._cancel_all_event = threading.Event()
        self._cancel_auto_mcq_event = threading.Event()
        self._cancel_coding_event = threading.Event()
        self._cancel_lock = threading.Lock()
        self._last_portal_poll = 0.0
        self._pending_review_mcq: MCQSolveResult | None = None
        self._op_seq = 0
        self._single_solve_queued = False
        self._cached_mcq_key: tuple[str, bool] | None = None
        self._cached_mcq_result: MCQSolveResult | None = None

    def _next_operation_id(self, kind: str) -> str:
        self._op_seq += 1
        tag = "cod" if kind.upper() == "CODING" else "mcq"
        return f"op-{tag}-{self._op_seq:04d}"

    @property
    def current_state(self) -> AppState:
        return self._state

    def _is_remote_enforcement_active(self) -> bool:
        if self._enforce_remote_access:
            return True
        if self._access_client is not None and self._access_client.is_configured:
            return True
        return bool(self._state.backend_url.strip())

    def _resolved_browser_profile_dir(self) -> tuple[bool, Path | None, str]:
        if self._is_remote_enforcement_active():
            if not self._state.student_authenticated or not (self._state.nxtwave_student_id or "").strip():
                return (
                    False,
                    None,
                    "Sign in with a verified student account before launching NxtWave browser session (fail-closed).",
                )
        base_dir = self._config_file.parent if self._config_file is not None else default_data_dir()
        prof_path = student_chrome_profile_dir(
            nxtwave_student_id=self._state.nxtwave_student_id,
            student_email=self._state.student_email,
            base_dir=base_dir,
        )
        return True, prof_path, ""

    def _effective_nxtwave_id(self, portal_identity_override: str | None = None) -> str:
        ident = self._state.real_portal_name if portal_identity_override is None else portal_identity_override
        portal_id, ambiguous = extract_portal_nxtwave_id(ident or "")
        if not self._use_mock_browser:
            if ambiguous:
                return ""
            return portal_id
        if ambiguous:
            return ""
        if portal_id:
            return portal_id
        return (self._state.nxtwave_student_id or "").strip().upper()

    def _emit_portal_identity_block(self, err_msg: str, *, kind: str = "MCQ") -> None:
        self._pending_review_mcq = None
        self._remote_stop_reason = err_msg
        self._cancel_auto_mcq_event.set()
        self._cancel_coding_event.set()
        self._auto_mcq_stop_requested = True
        is_coding = kind == "CODING"
        self._emit_state(
            auto_mcq_running=False,
            coding_automation_running=False,
            coding_status_label="Paused" if is_coding else self._state.coding_status_label,
            coding_execution_state=CodingExecutionState.PAUSED.value if is_coding else self._state.coding_execution_state,
            solver_mode=SolverMode.IDLE,
            execution_status=ExecutionStatus.ERROR,
            current_operation="Identity Blocked",
            pending_submit=False,
            pending_submit_kind="",
            mcq_error_reason=err_msg if not is_coding else self._state.mcq_error_reason,
            coding_error_reason=err_msg if is_coding else self._state.coding_error_reason,
            last_error_reason=err_msg,
            failed_operations_count=self._state.failed_operations_count + 1,
        )
        self._emit_log("ERROR", "IdentityGuard", err_msg)
        self.notification_emitted.emit("ERROR", "NxtWave Identity Verification Failed", err_msg)

    def _verify_portal_identity_for_automation(self, tab: Any | None, *, kind: str = "MCQ") -> tuple[bool, str]:
        """Fail closed if portal session identity is missing, ambiguous, logged out, or belongs to another student."""
        bound_id = (self._state.nxtwave_student_id or "").strip().upper()
        if self._use_mock_browser:
            ident = self._state.real_portal_name or ""
            portal_id, ambiguous = extract_portal_nxtwave_id(ident)
            if ambiguous:
                self._emit_portal_identity_block("Ambiguous NxtWave Student ID in portal session (fail-closed).", kind=kind)
                return False, ""
            if portal_id and bound_id and portal_id != bound_id:
                self._emit_portal_identity_block(
                    f"Portal NxtWave ID '{portal_id}' does not match signed-in account '{bound_id}' (cross-account block).",
                    kind=kind,
                )
                return False, ""
            return True, portal_id or bound_id

        if tab is None:
            self._emit_portal_identity_block("No active browser tab available for identity verification.", kind=kind)
            return False, ""

        status = None
        if self._browser_context is not None:
            status = inspect_portal_status(self._browser_context, channel=self._state.browser_channel)
            if not status.connected or not status.logged_in or status.portal_state == "LOGIN_PAGE":
                self._emit_portal_identity_block("NxtWave portal session is logged out or disconnected (fail-closed).", kind=kind)
                return False, ""
            ident_text = status.portal_identity
            portal_id = status.nxtwave_id
            ambiguous = status.identity_ambiguous
        else:
            ident_text = scrape_real_portal_identity(tab)
            portal_id, ambiguous = extract_portal_nxtwave_id(ident_text)

        if ident_text:
            self._emit_state(real_portal_name=ident_text)

        if ambiguous:
            self._emit_portal_identity_block(
                "Ambiguous NxtWave Student ID detected in browser portal header (fail-closed).",
                kind=kind,
            )
            return False, ""

        if (self._is_remote_enforcement_active() or bool(bound_id)) and not portal_id:
            self._emit_portal_identity_block(
                "Unable to verify logged-in NxtWave Student ID in browser portal (fail-closed).",
                kind=kind,
            )
            return False, ""

        if portal_id and bound_id and portal_id != bound_id:
            self._emit_portal_identity_block(
                f"Browser portal NxtWave ID '{portal_id}' does not match bound account '{bound_id}' (cross-account block).",
                kind=kind,
            )
            return False, ""

        return True, portal_id or bound_id

    def _build_student_profile_state(
        self,
        stu: dict[str, Any],
        perms: dict[str, bool] | None = None,
        *,
        fallback_status: str = "",
    ) -> dict[str, Any]:
        eff = str(stu.get("effective_status") or fallback_status or self._state.subscription_status or "unauthenticated")
        exp = str(stu.get("subscription_expiry") if "subscription_expiry" in stu else self._state.subscription_expiry or "")
        rem_days = int(stu.get("remaining_days") or 0) if eff == "active" else 0
        nxt_id = str(stu.get("nxtwave_student_id") or self._state.nxtwave_student_id or "")
        pend_nxt = str(stu.get("pending_nxtwave_student_id") or "")
        pay_st = str(stu.get("payment_status") or self._state.payment_status or "none")
        upi_ref = str(stu.get("latest_upi_txn_ref") or stu.get("upi_reference") or self._state.latest_upi_txn_ref or "")
        reg_dev_id = str(stu.get("registered_device_id") or "")
        reg_dev_lbl = str(stu.get("registered_device_label") or "")
        portal_fields = self._compute_portal_identity_fields(
            self._state.portal_nxtwave_id,
            ambiguous=("Ambiguous" in self._state.portal_id_status),
            bound_id_override=nxt_id,
        )
        return {
            "subscription_status": eff,
            "payment_status": pay_st,
            "latest_upi_txn_ref": upi_ref,
            "subscription_expiry": exp,
            "subscription_remaining_days": rem_days,
            "registered_device_id": reg_dev_id,
            "registered_device_label": reg_dev_lbl,
            "nxtwave_student_id": nxt_id,
            "pending_nxtwave_student_id": pend_nxt,
            "feature_permissions": dict(perms) if perms else self._state.feature_permissions,
            **portal_fields,
        }

    def _compute_portal_identity_fields(
        self,
        portal_id: str,
        ambiguous: bool,
        *,
        bound_id_override: str | None = None,
    ) -> dict[str, Any]:
        p_id = (portal_id or "").strip().upper()
        b_id = (self._state.nxtwave_student_id if bound_id_override is None else bound_id_override or "").strip().upper()
        if ambiguous:
            return {
                "portal_nxtwave_id": "",
                "portal_id_verified": False,
                "portal_id_status": "Ambiguous ID detected in portal (fail-closed)",
            }
        if not p_id:
            return {
                "portal_nxtwave_id": "",
                "portal_id_verified": False,
                "portal_id_status": "Not detected (open NxtWave portal & sign in)",
            }
        if b_id:
            if p_id == b_id:
                return {
                    "portal_nxtwave_id": p_id,
                    "portal_id_verified": True,
                    "portal_id_status": f"Verified ({p_id} matches bound account)",
                }
            return {
                "portal_nxtwave_id": p_id,
                "portal_id_verified": False,
                "portal_id_status": f"Mismatch (Portal {p_id} != Bound {b_id})",
            }
        return {
            "portal_nxtwave_id": p_id,
            "portal_id_verified": True,
            "portal_id_status": f"Auto-detected ({p_id})",
        }

    def _apply_access_decision_state(self, decision: AccessDecision, *, active_when_allowed: bool = True) -> None:
        prof = decision.student or {}
        eff = decision.effective_status or str(prof.get("effective_status") or self._state.subscription_status)
        fields = self._build_student_profile_state(
            prof,
            perms=dict(decision.permissions) if decision.permissions else None,
            fallback_status=eff,
        )
        # Ensure expired/suspended/revoked/pending never retain active permissions locally
        if eff in ("expired", "suspended", "revoked", "pending_payment", "unauthenticated"):
            fields["feature_permissions"] = {"single_mcq": False, "auto_mcq": False, "single_coding": False}
        self._emit_state(
            **fields,
            access_block_reason="" if decision.allowed else decision.detail,
            cloud_state=(
                (ConnectionState.CONNECTED if active_when_allowed else ConnectionState.BLOCKED)
                if decision.allowed
                else ConnectionState.BLOCKED
            ),
        )

    def _require_valid_device_identity(self, *, kind: str = "MCQ", block_message_prefix: str = "") -> bool:
        """Fail closed whenever local DPAPI installation device identity is invalid, missing, corrupted, or copied."""
        if self._state.device_identity_valid and (self._state.machine_id or "").strip():
            return True
        err = (
            self._state.device_identity_error
            or "Missing, corrupted, or copied installation device identity; protected operations blocked (fail-closed)."
        )
        if block_message_prefix:
            err = f"{block_message_prefix}: {err}"
        is_coding = kind == "CODING"
        self._emit_state(
            auto_mcq_running=False,
            coding_automation_running=False,
            coding_status_label="Error" if is_coding else self._state.coding_status_label,
            solver_mode=SolverMode.IDLE,
            execution_status=ExecutionStatus.ERROR,
            current_operation="Device Identity Blocked",
            pending_submit=False,
            pending_submit_kind="",
            access_block_reason=err,
            cloud_state=ConnectionState.BLOCKED,
            mcq_error_reason=err if not is_coding else self._state.mcq_error_reason,
            coding_error_reason=err if is_coding else self._state.coding_error_reason,
            last_error_reason=err,
            failed_operations_count=self._state.failed_operations_count + 1,
        )
        self._emit_log("ERROR", "DeviceIdentity", err)
        self.notification_emitted.emit("ERROR", "Device Identity Blocked", err)
        return False

    def _is_dry_run_mode(self, tab: Any | None = None) -> bool:
        return is_dry_run_active(tab, dry_run_flag=self._dry_run or self._state.dry_run)

    def _authorize_remote_feature(
        self,
        feature_key: str,
        *,
        kind: str = "MCQ",
        detail: str = "",
        nxtwave_id_override: str | None = None,
    ) -> bool:
        """Authoritative backend check executed before every automation operation."""
        if not self._is_remote_enforcement_active():
            return True
        if not self._require_valid_device_identity(kind=kind):
            return False
        if (self._access_client is None or not self._access_client.has_token) and self._state.subscription_status == "expired":
            decision = AccessDecision(
                allowed=False,
                reason_code="subscription_expired",
                effective_status="expired",
                detail="Your ₹100/month subscription has expired; manual UPI renewal approval is required.",
            )
            self._apply_access_decision_state(decision)
            is_coding = kind == "CODING"
            self._emit_state(
                auto_mcq_running=False,
                coding_automation_running=False,
                coding_status_label="Paused" if is_coding else self._state.coding_status_label,
                coding_execution_state=CodingExecutionState.PAUSED.value if is_coding else self._state.coding_execution_state,
                solver_mode=SolverMode.IDLE,
                execution_status=ExecutionStatus.ERROR,
                current_operation="Access Denied",
                pending_submit=False,
                pending_submit_kind="",
                mcq_error_reason=decision.detail if not is_coding else self._state.mcq_error_reason,
                coding_error_reason=decision.detail if is_coding else self._state.coding_error_reason,
                last_error_reason=decision.detail,
                failed_operations_count=self._state.failed_operations_count + 1,
            )
            self._emit_log("ERROR", "AccessControl", f"{feature_key} blocked: {decision.detail}")
            self.notification_emitted.emit("ERROR", "Subscription Expired", decision.detail)
            return False
        if self._access_client is None:
            burl = self._state.backend_url.strip()
            if not burl:
                decision = AccessDecision(
                    allowed=False,
                    reason_code="backend_unconfigured",
                    detail="BACKEND NOT CONFIGURED: HTTPS control backend is mandatory (fail-closed).",
                )
                self._apply_access_decision_state(decision)
                is_coding = kind == "CODING"
                self._emit_state(
                    auto_mcq_running=False,
                    coding_automation_running=False,
                    coding_status_label="Paused" if is_coding else self._state.coding_status_label,
                    coding_execution_state=CodingExecutionState.PAUSED.value if is_coding else self._state.coding_execution_state,
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.ERROR,
                    current_operation="Backend Required",
                    pending_submit=False,
                    pending_submit_kind="",
                    mcq_error_reason=decision.detail if not is_coding else self._state.mcq_error_reason,
                    coding_error_reason=decision.detail if is_coding else self._state.coding_error_reason,
                    last_error_reason=decision.detail,
                    failed_operations_count=self._state.failed_operations_count + 1,
                )
                self._emit_log("ERROR", "AccessControl", decision.detail)
                self.notification_emitted.emit("ERROR", "Backend Required", decision.detail)
                return False
            try:
                self._access_client = RemoteAccessClient(burl, allow_local_http=self._allow_local_http_backend)
            except ValueError as exc:
                self._emit_state(
                    auto_mcq_running=False,
                    coding_automation_running=False,
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.ERROR,
                    current_operation="Invalid Backend URL",
                    last_error_reason=str(exc),
                    failed_operations_count=self._state.failed_operations_count + 1,
                )
                self._emit_log("ERROR", "AccessControl", str(exc))
                return False

        effective_nxt = self._effective_nxtwave_id() if nxtwave_id_override is None else nxtwave_id_override
        decision = self._access_client.authorize_operation(
            feature_key,
            device_id=self._state.machine_id,
            nxtwave_student_id=effective_nxt,
            detail=detail,
        )
        self._last_revalidation_ts = time.monotonic()
        self._apply_access_decision_state(decision)
        if decision.allowed:
            self._remote_stop_reason = ""
            return True

        err_msg = decision.detail or f"Backend rejected {feature_key}."
        is_coding = kind == "CODING"
        self._emit_state(
            auto_mcq_running=False,
            coding_automation_running=False,
            coding_status_label="Paused" if is_coding else self._state.coding_status_label,
            coding_execution_state=CodingExecutionState.PAUSED.value if is_coding else self._state.coding_execution_state,
            solver_mode=SolverMode.IDLE,
            execution_status=ExecutionStatus.ERROR,
            current_operation="Access Denied",
            pending_submit=False,
            pending_submit_kind="",
            mcq_error_reason=err_msg if not is_coding else self._state.mcq_error_reason,
            coding_error_reason=err_msg if is_coding else self._state.coding_error_reason,
            last_error_reason=err_msg,
            failed_operations_count=self._state.failed_operations_count + 1,
        )
        self._emit_log("ERROR", "AccessControl", f"{feature_key} blocked by backend: {err_msg}")
        self.notification_emitted.emit("ERROR", "Access Denied", err_msg)
        return False

    def _check_remote_revalidation(self, active_feature: str) -> bool:
        """Periodically revalidate active automation with backend; returns True if automation must stop."""
        if not self._is_remote_enforcement_active() or self._access_client is None:
            return False
        now = time.monotonic()
        if (now - self._last_revalidation_ts) < self._revalidation_interval_s:
            return False
        self._last_revalidation_ts = now

        live_tab = None if self._use_mock_browser else get_active_tab(self._browser_context)
        ok_ident, live_nxt_id = self._verify_portal_identity_for_automation(
            live_tab, kind="CODING" if active_feature == "single_coding" else "MCQ"
        )
        if not ok_ident:
            return True

        decision = self._access_client.heartbeat(
            active_feature=active_feature,
            device_id=self._state.machine_id,
            nxtwave_student_id=live_nxt_id,
            detail=f"Revalidating {active_feature}",
        )
        self._apply_access_decision_state(decision)
        if decision.allowed:
            return False

        self._remote_stop_reason = f"Remote access disabled/suspended: {decision.detail}"
        self._cancel_all_event.set()
        self._cancel_auto_mcq_event.set()
        self._cancel_coding_event.set()
        self._auto_mcq_stop_requested = True
        self._emit_state(pending_submit=False, pending_submit_kind="")
        self._emit_log("ERROR", "AccessControl", self._remote_stop_reason)
        self.notification_emitted.emit("WARNING", "Automation Halted by Backend", decision.detail)
        return True

    def _should_stop_any(self) -> bool:
        return self._stop_requested or self._cancel_all_event.is_set()

    def _should_stop_auto_mcq(self) -> bool:
        if (
            self._stop_requested
            or self._cancel_all_event.is_set()
            or self._cancel_auto_mcq_event.is_set()
            or self._auto_mcq_stop_requested
        ):
            return True
        if self._state.auto_mcq_running and self._check_remote_revalidation("auto_mcq"):
            return True
        return False

    def _should_stop_coding(self) -> bool:
        if (
            self._stop_requested
            or self._cancel_all_event.is_set()
            or self._cancel_coding_event.is_set()
        ):
            return True
        if self._state.coding_automation_running and self._check_remote_revalidation("single_coding"):
            return True
        return False

    def _drain_pending_automation_commands(self) -> int:
        """Remove queued automation commands while preserving non-automation commands."""
        automation_cmds = {
            CommandType.SINGLE_SOLVE,
            CommandType.SOLVE_MCQ,
            CommandType.SOLVE_CODING,
            CommandType.START_AUTO_MCQ,
            CommandType.START_CODING_AUTOMATION,
            CommandType.TOGGLE_CODING_AUTOMATION,
            CommandType.CONFIRM_SUBMIT,
            CommandType.TOGGLE_AUTOPILOT,
        }
        kept: list[WorkerCommand] = []
        cancelled_count = 0
        while True:
            try:
                item = self._commands.get_nowait()
            except queue.Empty:
                break
            if item.command in automation_cmds:
                cancelled_count += 1
            else:
                kept.append(item)
        for item in kept:
            self._commands.put(item)
        self._auto_mcq_start_queued = False
        self._coding_start_queued = False
        return cancelled_count

    def enqueue(self, command: CommandType, **payload: str) -> None:
        if command == CommandType.STOP_ALL_AUTOMATION:
            with self._cancel_lock:
                self._cancel_all_event.set()
                self._cancel_auto_mcq_event.set()
                self._cancel_coding_event.set()
                self._auto_mcq_stop_requested = True
                self._drain_pending_automation_commands()
        elif command == CommandType.STOP_AUTO_MCQ:
            with self._cancel_lock:
                self._cancel_auto_mcq_event.set()
                self._auto_mcq_stop_requested = True
                # Remove any queued unstarted START_AUTO_MCQ without disturbing unrelated commands
                kept: list[WorkerCommand] = []
                while True:
                    try:
                        item = self._commands.get_nowait()
                    except queue.Empty:
                        break
                    if item.command not in (CommandType.START_AUTO_MCQ, CommandType.TOGGLE_AUTO_MCQ):
                        kept.append(item)
                for item in kept:
                    self._commands.put(item)
                self._auto_mcq_start_queued = False
        elif command == CommandType.TOGGLE_AUTO_MCQ:
            with self._cancel_lock:
                # Ignore instantaneous key-bounce (<40ms) immediately after starting via toggle
                if (time.monotonic() - self._last_auto_mcq_toggle_ts) < 0.04:
                    return
                if self._auto_mcq_active or self._state.auto_mcq_running:
                    self._cancel_auto_mcq_event.set()
                    self._auto_mcq_stop_requested = True
                    self._drain_pending_automation_commands()
                    stop_payload = dict(payload)
                    stop_payload.setdefault("reason", "Auto MCQ stopped via Toggle Auto MCQ shortcut.")
                    self._commands.put(WorkerCommand(command=CommandType.STOP_AUTO_MCQ, payload=stop_payload))
                    return
                if (
                    self._auto_mcq_start_queued
                    or self._coding_auto_active
                    or self._state.coding_automation_running
                    or self._state.autopilot_running
                    or self._state.solver_mode != SolverMode.IDLE
                ):
                    return
                self._auto_mcq_start_queued = True
                self._last_auto_mcq_toggle_ts = time.monotonic()
                self._commands.put(WorkerCommand(command=CommandType.START_AUTO_MCQ, payload=payload))
                return
        elif command == CommandType.START_AUTO_MCQ:
            with self._cancel_lock:
                if (
                    self._auto_mcq_active
                    or self._state.auto_mcq_running
                    or self._auto_mcq_start_queued
                ):
                    return
                self._auto_mcq_start_queued = True
        elif command == CommandType.STOP_CODING_AUTOMATION:
            with self._cancel_lock:
                self._cancel_coding_event.set()
                kept_coding: list[WorkerCommand] = []
                while True:
                    try:
                        item = self._commands.get_nowait()
                    except queue.Empty:
                        break
                    if item.command not in (
                        CommandType.START_CODING_AUTOMATION,
                        CommandType.TOGGLE_CODING_AUTOMATION,
                        CommandType.SOLVE_CODING,
                    ):
                        kept_coding.append(item)
                for item in kept_coding:
                    self._commands.put(item)
                self._coding_start_queued = False
        elif command == CommandType.TOGGLE_CODING_AUTOMATION:
            with self._cancel_lock:
                if self._coding_auto_active or self._state.coding_automation_running:
                    # Ignore instantaneous key-bounce (<15ms) immediately after starting via toggle
                    if (time.monotonic() - self._last_coding_toggle_start_ts) < 0.015:
                        return
                    self._cancel_coding_event.set()
                    kept_c: list[WorkerCommand] = []
                    while True:
                        try:
                            item = self._commands.get_nowait()
                        except queue.Empty:
                            break
                        if item.command not in (
                            CommandType.START_CODING_AUTOMATION,
                            CommandType.TOGGLE_CODING_AUTOMATION,
                        ):
                            kept_c.append(item)
                    for item in kept_c:
                        self._commands.put(item)
                    self._coding_start_queued = False
                    stop_payload = dict(payload)
                    stop_payload.setdefault("reason", "Coding automation stopped via toggle.")
                    self._commands.put(WorkerCommand(command=CommandType.STOP_CODING_AUTOMATION, payload=stop_payload))
                    return
                if (
                    self._coding_start_queued
                    or self._auto_mcq_active
                    or self._state.auto_mcq_running
                    or self._state.autopilot_running
                    or self._state.solver_mode != SolverMode.IDLE
                ):
                    return
                self._coding_start_queued = True
                self._last_coding_toggle_start_ts = time.monotonic()
                self._commands.put(WorkerCommand(command=CommandType.START_CODING_AUTOMATION, payload=payload))
                return
        elif command in (CommandType.SOLVE_MCQ, CommandType.SOLVE_CODING, CommandType.SINGLE_SOLVE):
            with self._cancel_lock:
                if (
                    self._single_solve_queued
                    or self._auto_mcq_active
                    or self._coding_auto_active
                    or self._state.solver_mode != SolverMode.IDLE
                ):
                    return
                self._single_solve_queued = True
        elif command == CommandType.START_CODING_AUTOMATION:
            with self._cancel_lock:
                if (
                    self._coding_auto_active
                    or self._state.coding_automation_running
                    or self._coding_start_queued
                ):
                    return
                self._coding_start_queued = True
        self._commands.put(WorkerCommand(command=command, payload=payload))

    def request_shutdown(self) -> None:
        self._stop_requested = True
        self._cancel_all_event.set()
        self._cancel_auto_mcq_event.set()
        self._cancel_coding_event.set()
        self._auto_mcq_stop_requested = True
        self.enqueue(CommandType.SHUTDOWN)

    def _emit_state(self, **changes: object) -> None:
        if "coding_automation_running" in changes or "auto_mcq_running" in changes:
            with self._cancel_lock:
                if changes.get("coding_automation_running") is False:
                    self._coding_auto_active = False
                elif changes.get("coding_automation_running") is True:
                    self._coding_auto_active = True
                if changes.get("auto_mcq_running") is False:
                    self._auto_mcq_active = False
                elif changes.get("auto_mcq_running") is True:
                    self._auto_mcq_active = True
        self._state = self._state.clone_with(**changes)
        self.state_changed.emit(self._state)

    def _emit_log(self, level: str, source: str, message: str) -> None:
        self.log_emitted.emit(make_log_entry(level, source, message))

    def run(self) -> None:
        mode_desc = "mock mode" if self._use_mock_browser else "Playwright worker mode"
        dry_suffix = f" | {DRY_RUN_BANNER_TEXT}" if self._dry_run else ""
        self._emit_log("INFO", "Worker", f"Worker thread started ({mode_desc}{dry_suffix}).")
        self.state_changed.emit(self._state)

        try:
            id_file = default_device_identity_path(config_file=self._config_file)
            load_or_create_device_identity(
                identity_file=id_file,
                protector=self._secret_protector,
                allow_create=not self._config_file.exists(),
            )
        except Exception:
            pass
        try:
            with dry_run_scope(self._dry_run):
                while not self._stop_requested:
                    try:
                        cmd = self._commands.get(timeout=self._poll_interval_s)
                    except queue.Empty:
                        if (
                            not self._use_mock_browser
                            and self._browser_context is not None
                            and self._state.solver_mode == SolverMode.IDLE
                            and not self._state.auto_mcq_running
                            and not self._state.coding_automation_running
                            and (time.time() - self._last_portal_poll) >= 1.5
                        ):
                            self._last_portal_poll = time.time()
                            try:
                                self._refresh_portal_status()
                            except Exception:
                                pass
                        continue

                    if cmd.command == CommandType.SHUTDOWN:
                        break
                    try:
                        self._handle_command(cmd)
                    except Exception as exc:
                        err_detail = f"{type(exc).__name__}: {exc}"
                        self._emit_state(
                            auto_mcq_running=False,
                            coding_automation_running=False,
                            coding_status_label="Error",
                            autopilot_running=False,
                            solver_mode=SolverMode.IDLE,
                            execution_status=ExecutionStatus.ERROR,
                            last_error_reason=err_detail,
                            last_testcase_summary=err_detail,
                        )
                        self._emit_log("ERROR", "Worker", f"Command {cmd.command.value} failed: {err_detail}")
                        self.notification_emitted.emit("ERROR", "Worker Error", err_detail)
        except Exception as exc:
            self._emit_log("ERROR", "Worker", f"Unhandled worker error: {exc}")
            self.notification_emitted.emit("ERROR", "Worker Error", str(exc))
        finally:
            self._cleanup_resources()
            self._emit_log("INFO", "Worker", "Worker thread stopped cleanly.")

    def _handle_command(self, cmd: WorkerCommand) -> None:
        c = cmd.command

        if c == CommandType.LAUNCH_BROWSER:
            self._handle_launch_browser()
        elif c == CommandType.CLOSE_BROWSER:
            self._handle_close_browser()
        elif c == CommandType.REFRESH_PORTAL_STATUS:
            self._refresh_portal_status()
        elif c == CommandType.SET_MCQ_MODE:
            raw_mode = cmd.payload.get("mcq_mode", McqMode.SINGLE.value)
            mode = McqMode.AUTO if raw_mode == McqMode.AUTO.value else McqMode.SINGLE
            try:
                update_config_fields(
                    self._config_file,
                    protector=self._secret_protector,
                    mcq_mode=mode.value,
                )
            except Exception:
                pass
            self._emit_state(mcq_mode=mode)
            self._emit_log("INFO", "MCQ", f"MCQ mode set to: {mode.value}")
        elif c == CommandType.TOGGLE_MCQ_MODE:
            if (
                self._auto_mcq_active
                or self._state.auto_mcq_running
                or self._state.autopilot_running
                or self._state.solver_mode != SolverMode.IDLE
            ):
                self._emit_log("WARNING", "MCQ", "Ignored mode switch while solver workflow is active.")
                self.notification_emitted.emit(
                    "WARNING",
                    "Mode Switch Locked",
                    f"Cannot switch MCQ mode while {self._state.current_operation} is active.",
                )
                return
            next_mode = McqMode.AUTO if self._state.mcq_mode == McqMode.SINGLE else McqMode.SINGLE
            try:
                update_config_fields(
                    self._config_file,
                    protector=self._secret_protector,
                    mcq_mode=next_mode.value,
                )
            except Exception:
                pass
            self._emit_state(mcq_mode=next_mode)
            self._emit_log("INFO", "MCQ", f"MCQ mode switched to: {next_mode.value}")
            self.notification_emitted.emit("INFO", "MCQ Mode Switched", f"Switched to {next_mode.value}.")
        elif c == CommandType.SET_ANSWER_SAFETY_MODE:
            raw_sm = cmd.payload.get("answer_safety_mode", AnswerSafetyMode.AUTOMATIC.value)
            sm = AnswerSafetyMode.REVIEW if raw_sm == AnswerSafetyMode.REVIEW.value else AnswerSafetyMode.AUTOMATIC
            self._emit_state(answer_safety_mode=sm)
            self._emit_log("INFO", "MCQ", f"Answer handling set to: {sm.value}")
        elif c == CommandType.UPDATE_API_KEY:
            self._handle_update_api_key(cmd.payload.get("api_key", ""))
        elif c in (CommandType.SINGLE_SOLVE, CommandType.SOLVE_MCQ, CommandType.SOLVE_CODING):
            self._handle_solve(c)
        elif c == CommandType.START_AUTO_MCQ:
            self._handle_start_auto_mcq()
        elif c == CommandType.TOGGLE_AUTO_MCQ:
            if self._auto_mcq_active or self._state.auto_mcq_running:
                self._cancel_auto_mcq_event.set()
                self._auto_mcq_stop_requested = True
                reason = cmd.payload.get("reason") or "Auto MCQ stopped via Toggle Auto MCQ shortcut."
                self._emit_state(
                    auto_mcq_running=False,
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.STOPPED,
                    current_operation="Stopped",
                    last_stop_reason=reason,
                )
                self._emit_log("WARNING", "AutoMCQ", reason)
            else:
                self._handle_start_auto_mcq()
        elif c == CommandType.STOP_AUTO_MCQ:
            self._cancel_auto_mcq_event.set()
            self._auto_mcq_stop_requested = True
            reason = cmd.payload.get("reason") or "Auto MCQ stopped by user."
            self._emit_state(
                auto_mcq_running=False,
                solver_mode=SolverMode.IDLE,
                execution_status=ExecutionStatus.STOPPED,
                current_operation="Stopped",
                last_stop_reason=reason,
            )
            self._emit_log("WARNING", "AutoMCQ", reason)
        elif c == CommandType.STOP_ALL_AUTOMATION:
            reason = cmd.payload.get("reason") or "Emergency Stop All triggered."
            self._handle_stop_all_automation(reason)
        elif c == CommandType.START_CODING_AUTOMATION:
            self._handle_start_coding_automation()
        elif c == CommandType.TOGGLE_CODING_AUTOMATION:
            if self._coding_auto_active or self._state.coding_automation_running:
                self._cancel_coding_event.set()
                reason = cmd.payload.get("reason") or "Single Coding Practice stopped via toggle."
                self._emit_state(
                    coding_automation_running=False,
                    coding_status_label="Stopped",
                    coding_execution_state=CodingExecutionState.PAUSED.value,
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.STOPPED,
                    current_operation="Stopped",
                    last_stop_reason=reason,
                )
                self._emit_log("WARNING", "CodingAutomation", reason)
            else:
                self._handle_start_coding_automation()
        elif c == CommandType.STOP_CODING_AUTOMATION:
            self._cancel_coding_event.set()
            reason = cmd.payload.get("reason") or "Single Coding Practice stopped by user."
            self._emit_state(
                coding_automation_running=False,
                coding_status_label="Stopped",
                coding_execution_state=CodingExecutionState.PAUSED.value,
                solver_mode=SolverMode.IDLE,
                execution_status=ExecutionStatus.STOPPED,
                current_operation="Stopped",
                last_stop_reason=reason,
            )
            self._emit_log("WARNING", "CodingAutomation", reason)
        elif c == CommandType.CONFIRM_SUBMIT:
            self._handle_confirm_submit()
        elif c == CommandType.TOGGLE_AUTOPILOT:
            running = not self._state.autopilot_running
            self._emit_state(
                autopilot_running=running,
                solver_mode=SolverMode.AUTOPILOT if running else SolverMode.IDLE,
            )
            self._emit_log(
                "SUCCESS" if running else "WARNING",
                "Auto-Pilot",
                "Auto-Pilot started." if running else "Auto-Pilot stopped immediately.",
            )
        elif c == CommandType.TOGGLE_TYPING:
            next_mode = TypingMode.LIVE if self._state.typing_mode == TypingMode.FAST else TypingMode.FAST
            self._emit_state(typing_mode=next_mode)
            self._emit_log("INFO", "Editor", f"Code injection mode switched to: {next_mode.value}")
        elif c == CommandType.UPDATE_SETTINGS:
            user_name = cmd.payload.get("user_name", self._state.user_name).strip() or self._state.user_name
            cloud_url = cmd.payload.get("cloud_endpoint", "").strip()
            try:
                update_config_fields(
                    self._config_file,
                    protector=self._secret_protector,
                    user_name=user_name,
                )
            except Exception as exc:
                self._emit_log("ERROR", "Settings", f"Failed to save profile settings: {exc}")
            self._emit_state(
                user_name=user_name,
                cloud_endpoint=cloud_url,
                cloud_state=ConnectionState.DISABLED,  # Telemetry disabled
            )
            self._emit_log("INFO", "Settings", "Updated local profile settings (telemetry disabled).")
        elif c == CommandType.CONFIGURE_BACKEND:
            self._handle_configure_backend(
                backend_url=cmd.payload.get("backend_url", ""),
                allow_local_http=cmd.payload.get("allow_local_http", "") == "1",
            )
        elif c == CommandType.STUDENT_REGISTER:
            self._handle_student_register(cmd.payload)
        elif c == CommandType.STUDENT_LOGIN:
            self._handle_student_login(cmd.payload)
        elif c == CommandType.STUDENT_LOGOUT:
            self._handle_student_logout()
        elif c == CommandType.SUBMIT_UPI_PAYMENT:
            self._handle_submit_upi_payment(cmd.payload)
        elif c == CommandType.REQUEST_ID_CHANGE:
            self._handle_request_id_change(cmd.payload)
        elif c == CommandType.REFRESH_ACCESS_STATUS:
            self._handle_refresh_access_status()
        elif c == CommandType.SEND_BUG_REPORT:
            msg = cmd.payload.get("message", "").strip()
            if not msg:
                self._emit_log("WARNING", "Feedback", "Bug report cancelled (empty message).")
                return
            self._emit_log("SUCCESS", "Feedback", f"Feedback recorded locally ({len(msg)} chars).")
            self.notification_emitted.emit("SUCCESS", "Feedback Recorded", "Saved locally (telemetry disabled).")

    def _ensure_access_client(self, backend_url: str = "", allow_local_http: bool = False) -> RemoteAccessClient:
        url = (backend_url or self._state.backend_url).strip()
        if self._access_client is None:
            self._access_client = RemoteAccessClient(url, allow_local_http=allow_local_http)
        elif url and url != self._access_client.backend_url:
            self._access_client.configure(url)
        return self._access_client

    def _handle_configure_backend(self, *, backend_url: str, allow_local_http: bool = False) -> None:
        cleaned = backend_url.strip().rstrip("/")
        if self._enforce_remote_access and not cleaned:
            err = "Student production build cannot disable mandatory HTTPS licensing backend."
            self._emit_log("ERROR", "AccessControl", err)
            self.notification_emitted.emit("ERROR", "Backend Required", err)
            return
        allow_http = bool(allow_local_http and not self._enforce_remote_access)
        try:
            client = self._ensure_access_client(cleaned, allow_local_http=allow_http)
            client.configure(cleaned)
        except ValueError as exc:
            self._emit_log("ERROR", "AccessControl", str(exc))
            self.notification_emitted.emit("ERROR", "Invalid Backend URL", str(exc))
            return

        try:
            update_config_fields(self._config_file, protector=self._secret_protector, backend_url=cleaned)
        except Exception:
            pass
        self._emit_state(
            backend_url=cleaned,
            cloud_state=ConnectionState.CONNECTING if cleaned else ConnectionState.DISABLED,
        )
        self._emit_log("INFO", "AccessControl", f"Backend URL configured: {cleaned or '(disabled)'}")

    def _reset_student_session(self, *, clear_persisted: bool, clear_api_key: bool, reason: str = "") -> None:
        """Tear down active jobs, tokens, leases, and Playwright browser session during sign-out or user switch."""
        self._cancel_all_event.set()
        self._cancel_auto_mcq_event.set()
        self._cancel_coding_event.set()
        self._auto_mcq_stop_requested = True
        self._drain_pending_automation_commands()
        self._pending_review_mcq = None
        self._cached_mcq_key = None
        self._cached_mcq_result = None
        self._single_solve_queued = False
        self._remote_stop_reason = ""

        self._close_playwright()
        self._active_browser_profile_dir = ""

        if self._access_client is not None:
            self._access_client.logout()

        if clear_api_key:
            self._gemini.set_api_key("")

        if clear_persisted:
            try:
                kwargs: dict[str, Any] = {
                    "auth_token": "",
                    "refresh_token": "",
                    "student_email": "",
                    "nxtwave_student_id": "",
                    "solved_count": 0,
                }
                if clear_api_key:
                    kwargs["api_key"] = ""
                update_config_fields(self._config_file, protector=self._secret_protector, **kwargs)
            except Exception:
                pass

        self._emit_state(
            user_name="Demo User" if clear_persisted else self._state.user_name,
            student_authenticated=False,
            student_email="",
            nxtwave_student_id="",
            pending_nxtwave_student_id="",
            portal_nxtwave_id="",
            portal_id_verified=False,
            portal_id_status="Not detected",
            subscription_status="unauthenticated",
            payment_status="none",
            latest_upi_txn_ref="",
            subscription_expiry="",
            subscription_remaining_days=0,
            registered_device_id="",
            registered_device_label="",
            feature_permissions={"single_mcq": False, "auto_mcq": False, "single_coding": False},
            access_block_reason=reason,
            cloud_state=ConnectionState.BLOCKED if self._is_remote_enforcement_active() else ConnectionState.DISABLED,
            browser_state=ConnectionState.DISCONNECTED,
            portal_state="DISCONNECTED",
            page_type=PageType.UNKNOWN,
            logged_in=False,
            real_portal_name="Waiting for Portal Login...",
            gemini_state=ConnectionState.DISCONNECTED if clear_api_key else self._state.gemini_state,
            has_api_key=False if clear_api_key else self._state.has_api_key,
            auto_mcq_running=False,
            coding_automation_running=False,
            autopilot_running=False,
            solver_mode=SolverMode.IDLE,
            execution_status=ExecutionStatus.IDLE,
            current_operation="Signed Out",
            pending_submit=False,
            pending_submit_kind="",
            solved_count=0,
            mcq_solved_count=0,
            coding_solved_count=0,
            verified_submissions_count=0,
            lifetime_solved_count=0 if clear_persisted else self._state.lifetime_solved_count,
        )

    def _handle_student_logout(self, reason: str = "Signed out of student account.") -> None:
        self._reset_student_session(clear_persisted=True, clear_api_key=True, reason=reason)
        self._emit_log("INFO", "AccessControl", reason)
        self.notification_emitted.emit("INFO", "Signed Out", "Student tokens, automation state, and browser session cleared.")

    def _is_account_switch(self, target_email: str, target_nxt: str) -> bool:
        prev_email = (self._state.student_email or "").strip().lower()
        prev_nxt = (self._state.nxtwave_student_id or "").strip().upper()
        t_email = target_email.strip().lower()
        t_nxt = target_nxt.strip().upper()
        return bool((prev_email and t_email and t_email != prev_email) or (prev_nxt and t_nxt and t_nxt != prev_nxt))

    def _handle_student_register(self, payload: dict[str, str]) -> None:
        if not self._require_valid_device_identity(block_message_prefix="Registration blocked"):
            return
        burl = payload.get("backend_url", "").strip() or self._state.backend_url
        if not burl:
            msg = "BACKEND NOT CONFIGURED: enter a valid HTTPS backend URL before registering."
            self._emit_state(access_block_reason=msg, cloud_state=ConnectionState.BLOCKED)
            self._emit_log("ERROR", "AccessControl", msg)
            self.notification_emitted.emit("ERROR", "Backend Required", msg)
            return
        target_email = payload.get("email", "").strip().lower()
        target_nxt = payload.get("nxtwave_student_id", "").strip().upper()
        switching = self._is_account_switch(target_email, target_nxt)
        if switching:
            self._reset_student_session(
                clear_persisted=True,
                clear_api_key=True,
                reason="Switching student account cleanly.",
            )
        if not target_nxt and self._state.portal_nxtwave_id and self._state.portal_id_verified:
            target_nxt = self._state.portal_nxtwave_id.strip().upper()
        if self._state.portal_nxtwave_id and target_nxt and self._state.portal_nxtwave_id != target_nxt:
            msg = (
                f"Authenticated portal NxtWave ID '{self._state.portal_nxtwave_id}' does not match "
                f"registration ID '{target_nxt}'. Sign in with the matching portal account."
            )
            self._emit_state(access_block_reason=msg, cloud_state=ConnectionState.BLOCKED)
            self._emit_log("ERROR", "IdentityGuard", msg)
            self.notification_emitted.emit("ERROR", "NxtWave ID Mismatch", msg)
            return
        try:
            client = self._ensure_access_client(burl, allow_local_http=self._allow_local_http_backend)
        except ValueError as exc:
            self._emit_state(access_block_reason=str(exc), cloud_state=ConnectionState.ERROR)
            self._emit_log("ERROR", "AccessControl", str(exc))
            self.notification_emitted.emit("ERROR", "Invalid Backend URL", str(exc))
            return
        ok, msg, data = client.register_student(
            student_name=payload.get("student_name", ""),
            email=payload.get("email", ""),
            password=payload.get("password", ""),
            nxtwave_student_id=target_nxt,
            device_id=self._state.machine_id,
            upi_txn_ref=payload.get("upi_txn_ref", ""),
        )
        if not ok:
            self._emit_state(access_block_reason=msg, cloud_state=ConnectionState.ERROR)
            self._emit_log("ERROR", "AccessControl", msg)
            self.notification_emitted.emit("ERROR", "Registration Failed", msg)
            return

        stu = data.get("student") or {}
        perms = data.get("permissions") or {"single_mcq": False, "auto_mcq": False, "single_coding": False}
        try:
            update_config_fields(
                self._config_file,
                protector=self._secret_protector,
                backend_url=client.backend_url,
                student_email=str(stu.get("email") or ""),
                nxtwave_student_id=str(stu.get("nxtwave_student_id") or ""),
                auth_token=client.auth_token,
                refresh_token=client.refresh_token,
                user_name=str(stu.get("student_name") or self._state.user_name),
            )
        except Exception:
            pass
        prof_fields = self._build_student_profile_state(stu, perms=perms, fallback_status="pending_payment")
        self._emit_state(
            backend_url=client.backend_url,
            student_authenticated=True,
            student_email=str(stu.get("email") or ""),
            user_name=str(stu.get("student_name") or self._state.user_name),
            access_block_reason="",
            cloud_state=ConnectionState.BLOCKED if prof_fields["subscription_status"] != "active" else ConnectionState.CONNECTED,
            **prof_fields,
        )
        self._emit_log("SUCCESS", "AccessControl", msg)
        self.notification_emitted.emit("SUCCESS", "Account Registered", msg)

    def _handle_student_login(self, payload: dict[str, str]) -> None:
        if not self._require_valid_device_identity(block_message_prefix="Sign-in blocked"):
            return
        burl = payload.get("backend_url", "").strip() or self._state.backend_url
        if not burl:
            msg = "BACKEND NOT CONFIGURED: enter a valid HTTPS backend URL before signing in."
            self._emit_state(access_block_reason=msg, cloud_state=ConnectionState.BLOCKED)
            self._emit_log("ERROR", "AccessControl", msg)
            self.notification_emitted.emit("ERROR", "Backend Required", msg)
            return
        target_email = payload.get("email", "").strip().lower()
        target_nxt = payload.get("nxtwave_student_id", "").strip().upper()
        switching = self._is_account_switch(target_email, target_nxt)
        if switching:
            self._reset_student_session(
                clear_persisted=True,
                clear_api_key=True,
                reason="Previous student session cleared for account switch.",
            )
        if not target_nxt and self._state.portal_nxtwave_id and self._state.portal_id_verified:
            target_nxt = self._state.portal_nxtwave_id.strip().upper()
        if self._state.portal_nxtwave_id and target_nxt and self._state.portal_nxtwave_id != target_nxt:
            msg = (
                f"Authenticated portal NxtWave ID '{self._state.portal_nxtwave_id}' does not match "
                f"entered NxtWave ID '{target_nxt}'."
            )
            self._emit_state(access_block_reason=msg, cloud_state=ConnectionState.BLOCKED)
            self._emit_log("ERROR", "IdentityGuard", msg)
            self.notification_emitted.emit("ERROR", "NxtWave ID Mismatch", msg)
            return
        try:
            client = self._ensure_access_client(burl, allow_local_http=self._allow_local_http_backend)
        except ValueError as exc:
            self._emit_state(access_block_reason=str(exc), cloud_state=ConnectionState.ERROR)
            self._emit_log("ERROR", "AccessControl", str(exc))
            self.notification_emitted.emit("ERROR", "Invalid Backend URL", str(exc))
            return
        login_nxt = target_nxt
        if not login_nxt and not switching:
            login_nxt = self._state.nxtwave_student_id
        ok, msg, data = client.login_student(
            email=payload.get("email", ""),
            password=payload.get("password", ""),
            device_id=self._state.machine_id,
            nxtwave_student_id=login_nxt,
        )
        if not ok:
            stu_err = data.get("student") if isinstance(data, dict) else None
            if not switching and self._state.student_authenticated:
                self._reset_student_session(clear_persisted=True, clear_api_key=False, reason=msg)
            if isinstance(stu_err, dict) and stu_err:
                eff_err = str(data.get("effective_status") or stu_err.get("effective_status") or "expired")
                client._last_effective_status = eff_err
                err_fields = self._build_student_profile_state(
                    stu_err,
                    perms={"single_mcq": False, "auto_mcq": False, "single_coding": False},
                    fallback_status=eff_err,
                )
                self._emit_state(
                    backend_url=client.backend_url,
                    student_authenticated=False,
                    student_email=str(stu_err.get("email") or payload.get("email", "").strip()),
                    access_block_reason=msg,
                    cloud_state=ConnectionState.BLOCKED,
                    **err_fields,
                )
            else:
                self._emit_state(
                    student_authenticated=False,
                    access_block_reason=msg,
                    cloud_state=ConnectionState.BLOCKED,
                )
            self._emit_log("ERROR", "AccessControl", msg)
            self.notification_emitted.emit("ERROR", "Login Denied", msg)
            return

        stu = data.get("student") or {}
        perms = data.get("permissions") or {}
        eff = str(stu.get("effective_status") or "pending_payment")
        new_email = str(stu.get("email") or "")
        new_nxt = str(stu.get("nxtwave_student_id") or "")
        # Even if login_nxt wasn't passed up-front, close browser if backend resolves a different student ID than open profile
        if self._browser_context is not None:
            base_dir = self._config_file.parent if self._config_file is not None else default_data_dir()
            expected_prof = str(student_chrome_profile_dir(nxtwave_student_id=new_nxt, student_email=new_email, base_dir=base_dir))
            if self._active_browser_profile_dir and self._active_browser_profile_dir != expected_prof:
                self._close_playwright()
                self._active_browser_profile_dir = ""
        try:
            update_config_fields(
                self._config_file,
                protector=self._secret_protector,
                backend_url=client.backend_url,
                student_email=new_email,
                nxtwave_student_id=new_nxt,
                auth_token=client.auth_token,
                refresh_token=client.refresh_token,
                user_name=str(stu.get("student_name") or self._state.user_name),
            )
        except Exception:
            pass
        prof_fields = self._build_student_profile_state(stu, perms=perms, fallback_status=eff)
        self._emit_state(
            backend_url=client.backend_url,
            student_authenticated=True,
            student_email=new_email,
            user_name=str(stu.get("student_name") or self._state.user_name),
            access_block_reason="" if eff == "active" else f"Subscription status is {eff}.",
            cloud_state=ConnectionState.CONNECTED if eff == "active" else ConnectionState.BLOCKED,
            **prof_fields,
        )
        self._emit_log("SUCCESS", "AccessControl", f"Signed in ({new_email}; status={eff}).")
        self.notification_emitted.emit("SUCCESS", "Signed In", f"Subscription status: {eff}")

    def _handle_submit_upi_payment(self, payload: dict[str, str]) -> None:
        burl = payload.get("backend_url", "").strip() or self._state.backend_url
        if not burl:
            msg = "BACKEND NOT CONFIGURED: enter HTTPS backend URL before submitting UPI reference."
            self._emit_log("ERROR", "Subscription", msg)
            self.notification_emitted.emit("ERROR", "Backend Required", msg)
            return
        try:
            client = self._ensure_access_client(burl, allow_local_http=self._allow_local_http_backend)
        except ValueError as exc:
            self._emit_log("ERROR", "Subscription", str(exc))
            self.notification_emitted.emit("ERROR", "Invalid Backend URL", str(exc))
            return

        upi_ref = payload.get("upi_txn_ref", "").strip()
        months = int(payload.get("months") or "1")
        if client.has_token and self._state.subscription_status != "expired":
            ok, msg = client.submit_upi_payment(upi_ref, months=months)
        else:
            email = payload.get("email", "").strip() or self._state.student_email
            pw = payload.get("password", "")
            if not email or not pw:
                msg = "Enter your Student Email and Password to submit ₹100 UPI renewal."
                self._emit_log("ERROR", "Subscription", msg)
                self.notification_emitted.emit("ERROR", "Credentials Required", msg)
                return
            ok, msg = client.submit_renewal_upi(
                email=email,
                password=pw,
                device_id=self._state.machine_id,
                upi_txn_ref=upi_ref,
                months=months,
            )
        self._emit_log("SUCCESS" if ok else "ERROR", "Subscription", msg)
        self.notification_emitted.emit("SUCCESS" if ok else "ERROR", "UPI Payment", msg)
        if ok:
            self._emit_state(payment_status="pending", latest_upi_txn_ref=upi_ref)
            if client.has_token:
                self._handle_refresh_access_status()

    def _handle_request_id_change(self, payload: dict[str, str]) -> None:
        client = self._ensure_access_client()
        new_id = payload.get("new_nxtwave_student_id", "").strip().upper()
        bound_id = (self._state.nxtwave_student_id or "").strip().upper()
        if bound_id and new_id == bound_id:
            msg = "Enter a different replacement NxtWave Student ID (bound ID cannot be changed independently)."
            self._emit_log("WARNING", "AccessControl", msg)
            self.notification_emitted.emit("WARNING", "ID Change Request", msg)
            return
        ok, msg = client.request_id_change(
            new_id,
            payload.get("reason", "Student requested ID update"),
        )
        if ok:
            self._emit_state(pending_nxtwave_student_id=new_id)
        self._emit_log("INFO" if ok else "ERROR", "AccessControl", msg)
        self.notification_emitted.emit("INFO" if ok else "ERROR", "ID Change Request", msg)

    def _handle_refresh_access_status(self) -> None:
        if not self._is_remote_enforcement_active() or self._access_client is None:
            return
        decision = self._access_client.fetch_status()
        self._apply_access_decision_state(decision)
        if not decision.allowed:
            self._emit_log("WARNING", "AccessControl", f"Access status: {decision.detail}")

    def _handle_launch_browser(self) -> None:
        if self._is_remote_enforcement_active() and not self._require_valid_device_identity(block_message_prefix="Browser launch blocked"):
            return
        ok_prof, prof_path, prof_err = self._resolved_browser_profile_dir()
        if not ok_prof or prof_path is None:
            self._emit_state(
                browser_state=ConnectionState.ERROR,
                logged_in=False,
                access_block_reason=prof_err,
                last_error_reason=prof_err,
            )
            self._emit_log("ERROR", "AccessControl", prof_err)
            self.notification_emitted.emit("ERROR", "Browser Launch Blocked", prof_err)
            return

        if self._use_mock_browser:
            self._active_browser_profile_dir = str(prof_path)
            self._emit_state(browser_state=ConnectionState.CONNECTING)
            self._emit_log("INFO", "Browser", "Launching Chromium (mock session)...")
            time.sleep(0.05)
            self._emit_state(
                browser_state=ConnectionState.CONNECTED,
                portal_state="PRACTICE_ACTIVE",
                page_type=PageType.MCQ_PRACTICE,
                logged_in=True,
                real_portal_name="Mock Student Portal",
                active_url="https://learning.ccbp.in/",
            )
            self._emit_log("SUCCESS", "Browser", "Mock browser ready at https://learning.ccbp.in/")
            return

        if self._browser_context is not None:
            self._emit_log("WARNING", "Browser", "Browser session is already running.")
            return

        self._emit_state(browser_state=ConnectionState.CONNECTING, last_error_reason="")
        try:
            if self._playwright_factory is not None:
                self._playwright_cm = self._playwright_factory()
            else:
                env_ok, env_err = check_browser_environment()
                if not env_ok:
                    self._emit_state(
                        browser_state=ConnectionState.ERROR,
                        logged_in=False,
                        last_error_reason=env_err,
                    )
                    self._emit_log("ERROR", "Browser", env_err)
                    self.notification_emitted.emit("ERROR", "Browser Setup Required", env_err)
                    return
                from playwright.sync_api import sync_playwright
                self._playwright_cm = sync_playwright()

            self._playwright_obj = self._playwright_cm.__enter__()
            prof_path.mkdir(parents=True, exist_ok=True)
            profile_dir = str(prof_path)
            ctx, channel, err = launch_browser_session(self._playwright_obj, profile_dir)
            if ctx is None:
                self._emit_state(
                    browser_state=ConnectionState.ERROR,
                    logged_in=False,
                    last_error_reason=err,
                )
                self._emit_log("ERROR", "Browser", f"Failed to launch browser: {err}")
                self.notification_emitted.emit("ERROR", "Browser Launch Failed", err)
                self._close_playwright()
                return

            if err:
                self._emit_log("WARNING", "Browser", err)
            self._browser_context = ctx
            tag_dry_run_target(ctx, self._dry_run)
            self._active_browser_profile_dir = profile_dir
            status = inspect_portal_status(ctx, channel=channel)
            portal_fields = self._compute_portal_identity_fields(status.nxtwave_id, status.identity_ambiguous)
            self._emit_state(
                browser_state=ConnectionState.CONNECTED,
                browser_channel=status.channel,
                portal_state=status.portal_state,
                page_type=status.page_type,
                logged_in=status.logged_in,
                real_portal_name=status.portal_identity,
                active_url=status.active_url,
                last_error_reason="",
                **portal_fields,
            )
            self._emit_log("SUCCESS", "Browser", f"Browser ready ({channel}) at {status.active_url} [{status.page_type.value}]")
        except Exception as exc:
            err_msg = f"Browser launch exception: {exc}"
            self._emit_state(
                browser_state=ConnectionState.ERROR,
                logged_in=False,
                last_error_reason=err_msg,
            )
            self._emit_log("ERROR", "Browser", err_msg)
            self.notification_emitted.emit("ERROR", "Browser Launch Failed", err_msg)
            self._close_playwright()

    def _refresh_portal_status(self):
        if self._use_mock_browser or self._browser_context is None:
            return None
        tag_dry_run_target(self._browser_context, self._dry_run)
        status = inspect_portal_status(self._browser_context, channel=self._state.browser_channel)
        if not status.connected:
            self._close_playwright()
            self._emit_state(
                browser_state=ConnectionState.DISCONNECTED,
                portal_state="DISCONNECTED",
                page_type=PageType.UNKNOWN,
                logged_in=False,
                real_portal_name="Disconnected",
                pending_submit=False,
                pending_submit_kind="",
                auto_mcq_running=False,
                autopilot_running=False,
                solver_mode=SolverMode.IDLE,
                current_operation="Browser Disconnected",
            )
            self._emit_log("WARNING", "Browser", "Browser session disconnected.")
            return status

        prev_url = self._state.active_url
        prev_type = self._state.page_type
        portal_fields = self._compute_portal_identity_fields(status.nxtwave_id, status.identity_ambiguous)
        self._emit_state(
            browser_state=ConnectionState.CONNECTED,
            portal_state=status.portal_state,
            page_type=status.page_type,
            logged_in=status.logged_in,
            real_portal_name=status.portal_identity,
            active_url=status.active_url or self._state.active_url,
            **portal_fields,
        )
        if (status.active_url and status.active_url != prev_url) or status.page_type != prev_type:
            self._emit_log("INFO", "Portal", f"Page detected: {status.page_type.value} ({status.active_url})")
        return status

    def _record_verified_submission(self, kind: str) -> tuple[int, int, int, int, int]:
        mcq_cnt = self._state.mcq_solved_count + (1 if kind == "MCQ" else 0)
        coding_cnt = self._state.coding_solved_count + (1 if kind == "CODING" else 0)
        total_session = mcq_cnt + coding_cnt
        verified_cnt = self._state.verified_submissions_count + 1
        lifetime_cnt = self._state.lifetime_solved_count + 1
        try:
            update_config_fields(
                self._config_file,
                protector=self._secret_protector,
                solved_count=lifetime_cnt,
            )
        except Exception:
            pass
        return mcq_cnt, coding_cnt, total_session, verified_cnt, lifetime_cnt

    def _handle_stop_all_automation(self, reason: str) -> None:
        was_running = (
            self._state.auto_mcq_running
            or self._state.coding_automation_running
            or self._state.autopilot_running
            or self._state.solver_mode != SolverMode.IDLE
            or self._state.pending_submit
        )
        self._emit_state(
            auto_mcq_running=False,
            coding_automation_running=False,
            coding_status_label="Stopped" if self._state.coding_automation_running else "Idle",
            coding_execution_state=CodingExecutionState.PAUSED.value if self._state.coding_automation_running else self._state.coding_execution_state,
            autopilot_running=False,
            solver_mode=SolverMode.IDLE,
            execution_status=ExecutionStatus.STOPPED,
            current_operation="Emergency Stopped",
            pending_submit=False,
            pending_submit_kind="",
            last_stop_reason=reason,
            last_error_reason="",
        )
        note = "Active automation cancelled" if was_running else "Stop All acknowledged (no active automation)"
        self._emit_log("WARNING", "EmergencyStop", f"{note}: {reason}")
        self.notification_emitted.emit("WARNING", "Emergency Stop", f"{note}. Browser and config preserved.")

    def _handle_close_browser(self) -> None:
        self._close_playwright()
        self._cached_mcq_key = None
        self._cached_mcq_result = None
        self._emit_state(
            browser_state=ConnectionState.DISCONNECTED,
            portal_state="DISCONNECTED",
            logged_in=False,
            real_portal_name="Waiting for Portal Login...",
            pending_submit=False,
            autopilot_running=False,
            solver_mode=SolverMode.IDLE,
        )
        self._emit_log("INFO", "Browser", "Browser session closed.")

    def _handle_update_api_key(self, raw_key: str) -> None:
        key = raw_key.strip()
        if not key:
            self._gemini.set_api_key("")
            try:
                update_config_fields(
                    self._config_file,
                    protector=self._secret_protector,
                    api_key="",
                )
            except SecureStorageError as exc:
                self._emit_log("ERROR", "Gemini", f"Secure storage error: {exc}")
            self._emit_state(gemini_state=ConnectionState.ERROR, has_api_key=False)
            self._emit_log("WARNING", "Gemini", "API key cleared; Gemini disconnected.")
            self.notification_emitted.emit("WARNING", "Gemini Key Missing", "Please provide a valid Gemini API key.")
            return

        if not self._use_mock_browser:
            self._gemini.set_api_key(key)
            res = self._gemini.lock_best_working_model()
            if res.invalid_key:
                self._emit_state(gemini_state=ConnectionState.ERROR, has_api_key=False)
                self._emit_log("ERROR", "Gemini", f"Invalid Gemini API key: {res.error}")
                self.notification_emitted.emit("ERROR", "Invalid API Key", res.error)
                return
            active_model = res.active_model
        else:
            self._gemini.set_api_key(key)
            active_model = "gemini-2.5-flash"

        try:
            update_config_fields(
                self._config_file,
                protector=self._secret_protector,
                api_key=key,
            )
        except SecureStorageError as exc:
            self._emit_state(gemini_state=ConnectionState.ERROR, has_api_key=False)
            self._emit_log("ERROR", "Gemini", f"Failed to encrypt/save API key: {exc}")
            self.notification_emitted.emit("ERROR", "Secure Storage Error", str(exc))
            return

        self._emit_state(
            gemini_state=ConnectionState.CONNECTED,
            has_api_key=True,
            active_model=active_model,
        )
        mode_note = " (mock)" if self._use_mock_browser else ""
        self._emit_log("SUCCESS", "Gemini", f"API key encrypted and saved locally; model {active_model}{mode_note}.")
        self.notification_emitted.emit("SUCCESS", "Gemini Ready", f"Model locked: {active_model}{mode_note}.")

    def _handle_solve(self, cmd_type: CommandType) -> None:
        with self._cancel_lock:
            self._single_solve_queued = False
        if self._state.autopilot_running or self._state.auto_mcq_running or self._state.coding_automation_running or self._state.solver_mode != SolverMode.IDLE:
            self._emit_log("WARNING", "Solver", "Ignored single solve while another solver operation is active.")
            return

        is_coding_req = cmd_type == CommandType.SOLVE_CODING
        req_feature = "single_coding" if is_coding_req else "single_mcq"
        kind_label = "CODING" if is_coding_req else "MCQ"
        self._cancel_all_event.clear()

        if self._use_mock_browser:
            op_id = self._next_operation_id(kind_label)
            ok_ident, verified_nxt = self._verify_portal_identity_for_automation(None, kind=kind_label)
            if not ok_ident:
                return
            if not self._authorize_remote_feature(req_feature, kind=kind_label, detail="Manual Single Solve", nxtwave_id_override=verified_nxt):
                return
            is_coding = cmd_type == CommandType.SOLVE_CODING
            q_type = "CODING" if is_coding else ("SINGLE_CHOICE" if cmd_type == CommandType.SOLVE_MCQ else "AUTO_MCQ")
            page_type = PageType.CODING_PRACTICE if is_coding else PageType.MCQ_PRACTICE
            self._emit_state(
                solver_mode=SolverMode.SINGLE,
                execution_status=ExecutionStatus.ANALYZING,
                current_operation="Analyzing (Mock)",
                current_operation_id=op_id,
                active_workflow_kind=kind_label,
                failure_stage="",
                page_type=page_type,
                last_question_type=q_type,
                current_question_number="#1" if not is_coding else "—",
                current_question_id="MOCK-Q1",
                last_error_reason="",
                last_stop_reason="",
                last_testcase_summary="" if not is_coding else self._state.last_testcase_summary,
                mcq_error_reason="" if not is_coding else self._state.mcq_error_reason,
                coding_error_reason="" if is_coding else ("" if self._state.coding_status_label == "Error" else self._state.coding_error_reason),
                coding_status_label="Running" if is_coding else ("Idle" if self._state.coding_status_label == "Error" else self._state.coding_status_label),
                coding_operation="Analyzing (Mock)" if is_coding else "Idle",
            )
            self._emit_log("INFO", "Solver", f"Running mock solve ({q_type}, op={op_id})...")
            time.sleep(0.05)
            if self._should_stop_any():
                self._handle_stop_all_automation("Stopped during mock solve.")
                return

            if is_coding:
                self._emit_state(
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.ANSWER_SELECTED,
                    current_operation="Code Ready (Awaiting Confirm)",
                    coding_operation="Code Ready",
                    coding_status_label="Idle",
                    coding_generation_result="Generated (mock)",
                    coding_editor_result="Injected (mock)",
                    coding_testcase_result="Passed 4 / 4 testcases (mock)",
                    coding_submission_result="Awaiting Confirm & Submit",
                    coding_error_reason="",
                    last_selection_result="Code ready (mock)",
                    last_testcase_summary="Passed 4 / 4 testcases (mock)",
                    last_submission_result=self._state.last_submission_result,
                    last_attempt="1 / 3",
                    pending_submit=True,
                    pending_submit_kind="CODING",
                )
            else:
                self._emit_state(
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.ANSWER_SELECTED,
                    current_operation="Answer Ready (Awaiting Confirm)",
                    mcq_selection_result="[1] Mock Option",
                    mcq_submission_result="Awaiting Confirm & Submit",
                    mcq_error_reason="",
                    last_selection_result="[1] Mock Option",
                    last_testcase_summary="[1] Mock Option",
                    last_submission_result=self._state.last_submission_result,
                    last_attempt="1 / 1",
                    pending_submit=True,
                    pending_submit_kind="MCQ",
                )
            self._emit_log("SUCCESS", "Solver", "Answer Ready (awaiting Confirm & Submit; solved count unchanged until verified submit).")
            return

        tab = get_active_tab(self._browser_context)
        if tab is None:
            err = "No active browser tab. Launch Browser first."
            self._emit_state(
                execution_status=ExecutionStatus.ERROR,
                current_operation="Error",
                failed_operations_count=self._state.failed_operations_count + 1,
                last_error_reason=err,
            )
            self._emit_log("ERROR", "Solver", err)
            self.notification_emitted.emit("WARNING", "Browser Disconnected", "Launch Browser before solving.")
            return

        ok_ident, verified_nxt = self._verify_portal_identity_for_automation(tab, kind=kind_label)
        if not ok_ident:
            return
        if not self._authorize_remote_feature(req_feature, kind=kind_label, detail="Manual Single Solve", nxtwave_id_override=verified_nxt):
            return

        status = self._refresh_portal_status()
        page_type = status.page_type if status is not None else detect_page_type(tab)

        if cmd_type == CommandType.SOLVE_MCQ and page_type != PageType.MCQ_PRACTICE:
            err = f"Refused MCQ solve: active page is '{page_type.value}', not MCQ Practice."
            self._emit_state(
                execution_status=ExecutionStatus.ERROR,
                current_operation="Mode Mismatch",
                failed_operations_count=self._state.failed_operations_count + 1,
                mcq_error_reason=err,
                last_error_reason=err,
            )
            self._emit_log("WARNING", "MCQSolver", err)
            self.notification_emitted.emit("WARNING", "Page Type Mismatch", err)
            return

        if cmd_type == CommandType.SOLVE_CODING and page_type != PageType.CODING_PRACTICE:
            err = f"Refused Coding solve: active page is '{page_type.value}', not Coding Practice."
            self._emit_state(
                execution_status=ExecutionStatus.ERROR,
                current_operation="Mode Mismatch",
                failed_operations_count=self._state.failed_operations_count + 1,
                coding_error_reason=err,
                last_error_reason=err,
            )
            self._emit_log("WARNING", "CodingSolver", err)
            self.notification_emitted.emit("WARNING", "Page Type Mismatch", err)
            return

        if page_type not in (PageType.MCQ_PRACTICE, PageType.CODING_PRACTICE):
            err = f"Cannot solve on '{page_type.value}'. Open an MCQ or Coding Practice page."
            self._emit_state(
                execution_status=ExecutionStatus.ERROR,
                current_operation="Unsupported Page",
                failed_operations_count=self._state.failed_operations_count + 1,
                last_error_reason=err,
            )
            self._emit_log("WARNING", "Solver", err)
            return

        is_coding = page_type == PageType.CODING_PRACTICE
        mode_label = "CODING" if is_coding else "MCQ"
        op_id = self._next_operation_id(mode_label)
        if is_coding:
            self._emit_state(
                solver_mode=SolverMode.SINGLE,
                execution_status=ExecutionStatus.ANALYZING,
                current_operation="Analyzing CODING",
                current_operation_id=op_id,
                active_workflow_kind="CODING",
                failure_stage="",
                page_type=page_type,
                last_question_type="CODING",
                coding_operation="Analyzing Coding Question",
                coding_status_label="Running",
                coding_generation_result="Generating...",
                coding_editor_result="Pending",
                coding_testcase_result="Pending",
                coding_submission_result="Pending",
                coding_error_reason="",
                mcq_error_reason="",
                mcq_reasoning_summary="",
                last_testcase_summary="",
                last_error_reason="",
                last_stop_reason="",
                pending_submit=False,
                pending_submit_kind="",
            )
        else:
            # Completely isolate MCQ run from any stale Coding failure or testcase banner!
            stale_coding_err = self._state.coding_status_label == "Error" or bool(self._state.coding_error_reason)
            self._emit_state(
                solver_mode=SolverMode.SINGLE,
                execution_status=ExecutionStatus.ANALYZING,
                current_operation="Analyzing MCQ",
                current_operation_id=op_id,
                active_workflow_kind="MCQ",
                failure_stage="",
                page_type=page_type,
                last_question_type="MCQ",
                mcq_selection_result="Analyzing...",
                mcq_submission_result="Pending",
                mcq_reasoning_summary="",
                mcq_confidence=0.0,
                mcq_needs_manual_review=False,
                mcq_error_reason="",
                mcq_diagnostics={},
                coding_operation="Idle",
                coding_status_label="Idle" if stale_coding_err else self._state.coding_status_label,
                coding_execution_state="IDLE" if stale_coding_err else self._state.coding_execution_state,
                coding_testcase_result="No run yet" if stale_coding_err else self._state.coding_testcase_result,
                coding_error_reason="" if stale_coding_err else self._state.coding_error_reason,
                last_testcase_summary="",
                last_error_reason="",
                last_stop_reason="",
                pending_submit=False,
                pending_submit_kind="",
            )

        if is_coding:
            res = solve_coding_question(
                tab,
                self._gemini,
                live_typing_mode=(self._state.typing_mode == TypingMode.LIVE),
                confirm_submit=False,
                should_stop=self._should_stop_any,
                log=lambda lvl, m: self._emit_log(lvl, "CodingSolver", m),
            )
            if res.cancelled or self._should_stop_any():
                self._handle_stop_all_automation(res.error or "Coding solve cancelled.")
                return
            allow_pending = res.pending_confirmation
            self._emit_state(
                solver_mode=SolverMode.IDLE,
                execution_status=ExecutionStatus.ANSWER_SELECTED if res.ok else ExecutionStatus.ERROR,
                current_operation="Code Ready" if res.ok else "Coding Failed",
                coding_operation="Code Ready" if res.ok else "Coding Failed",
                coding_status_label="Idle" if res.ok else "Error",
                failure_stage="" if res.ok else "coding_execution",
                coding_generation_result="Generated" if res.generated_code else "Failed",
                coding_editor_result=res.editor_result or ("Injected" if res.ok else "Not injected"),
                coding_testcase_result=res.summary or res.error or "Completed",
                coding_submission_result="Awaiting Confirm & Submit" if res.ok else "Not submitted",
                coding_error_reason="" if res.ok else (res.error or "Coding solve failed."),
                last_error_reason="" if res.ok else (res.error or "Coding solve failed."),
                failed_operations_count=self._state.failed_operations_count + (0 if res.ok else 1),
                last_testcase_summary=res.summary or res.error or "Completed",
                last_selection_result=self._state.last_selection_result,
                last_submission_result=self._state.last_submission_result,
                last_attempt=f"{res.attempts_used} / 3",
                pending_submit=allow_pending,
                pending_submit_kind="CODING" if allow_pending else "",
            )
            if res.ok:
                self._emit_log("SUCCESS", "CodingSolver", "All testcases passed. Ready for user confirmation to submit.")
                self.notification_emitted.emit("SUCCESS", "Ready to Submit", "All testcases passed. Click Confirm & Submit to submit.")
            else:
                self._emit_log("ERROR", "CodingSolver", res.error or "Coding solve failed.")
                if res.invalid_key:
                    self._emit_state(gemini_state=ConnectionState.ERROR)
        else:
            is_review = self._state.answer_safety_mode == AnswerSafetyMode.REVIEW
            prefetched: dict[str, Any] | None = None
            res_mcq: MCQSolveResult | None = None
            try:
                prefetched = extract_mcq_and_blanks(tab)
            except Exception as exc:
                res_mcq = MCQSolveResult(
                    ok=False,
                    failure_stage="dom_extraction",
                    needs_manual_review=True,
                    review_only_pending=True,
                    error=f"DOM extraction failed: {exc}",
                )

            if res_mcq is None and isinstance(prefetched, dict):
                fp_cur = compute_question_fingerprint(prefetched)
                cache_key = (fp_cur, bool(is_review))
                if self._cached_mcq_key == cache_key and self._cached_mcq_result is not None and self._cached_mcq_result.ok:
                    res_mcq = self._cached_mcq_result
                    self._emit_log("INFO", "MCQSolver", f"Reused validated result (op={op_id}, fp={fp_cur[:12]}); duplicate Gemini request avoided.")
                else:
                    res_mcq = solve_mcq_or_fill_blank(
                        tab,
                        self._gemini,
                        confirm_submit=False,
                        log=lambda lvl, m: self._emit_log(lvl, "MCQSolver", m),
                        prefetched_data=prefetched,
                        should_stop=self._should_stop_any,
                        review_only=is_review,
                    )
                    if res_mcq.ok:
                        self._cached_mcq_key = cache_key
                        self._cached_mcq_result = res_mcq
                    else:
                        self._cached_mcq_key = None
                        self._cached_mcq_result = None
            elif res_mcq is None:
                res_mcq = solve_mcq_or_fill_blank(
                    tab,
                    self._gemini,
                    confirm_submit=False,
                    log=lambda lvl, m: self._emit_log(lvl, "MCQSolver", m),
                    prefetched_data=prefetched,
                    should_stop=self._should_stop_any,
                    review_only=is_review,
                )

            if res_mcq.cancelled or self._should_stop_any():
                self._pending_review_mcq = None
                self._handle_stop_all_automation(res_mcq.error or "MCQ solve cancelled.")
                return
            self._pending_review_mcq = res_mcq if (res_mcq.ok and res_mcq.review_only_pending) else None
            allow_pending_mcq = res_mcq.pending_confirmation
            self._emit_state(
                solver_mode=SolverMode.IDLE,
                execution_status=ExecutionStatus.ANSWER_SELECTED if res_mcq.ok else ExecutionStatus.ERROR,
                current_operation=("Review Ready" if res_mcq.review_only_pending else "Answer Ready") if res_mcq.ok else "MCQ Failed",
                current_operation_id=op_id,
                active_workflow_kind="MCQ",
                failure_stage="" if res_mcq.ok else (res_mcq.failure_stage or "validation"),
                current_question_id=res_mcq.question_fingerprint[:10] if res_mcq.question_fingerprint else self._state.current_question_id,
                current_question_number=res_mcq.question_number or self._state.current_question_number,
                last_question_type=res_mcq.question_type,
                mcq_selection_result=res_mcq.selection_summary or (res_mcq.error if not res_mcq.ok else "Selected"),
                mcq_submission_result=("Awaiting Review & Confirm" if res_mcq.review_only_pending else "Awaiting Confirm & Submit") if res_mcq.ok else "Not submitted",
                mcq_reasoning_summary=res_mcq.reasoning,
                mcq_confidence=res_mcq.confidence,
                mcq_needs_manual_review=res_mcq.needs_manual_review,
                mcq_error_reason="" if res_mcq.ok else (res_mcq.error or "MCQ solve failed."),
                mcq_diagnostics=res_mcq.diagnostics.to_dict(),
                last_selection_result=res_mcq.selection_summary or (res_mcq.error if not res_mcq.ok else "Selected"),
                last_submission_result=self._state.last_submission_result,
                last_error_reason="" if res_mcq.ok else (res_mcq.error or "MCQ solve failed."),
                failed_operations_count=self._state.failed_operations_count + (0 if res_mcq.ok else 1),
                last_testcase_summary=res_mcq.selection_summary if res_mcq.ok else "",
                last_attempt="1 / 1",
                pending_submit=allow_pending_mcq,
                pending_submit_kind="MCQ" if allow_pending_mcq else "",
            )
            if res_mcq.ok:
                msg_prefix = "Review Mode — Proposed" if res_mcq.review_only_pending else "Answer Ready"
                self._emit_log("SUCCESS", "MCQSolver", f"{msg_prefix} (op={op_id}, type={res_mcq.question_type}, {res_mcq.selection_summary}) | Reason: {res_mcq.reasoning}")
                self.notification_emitted.emit("SUCCESS", msg_prefix, "Click Confirm & Submit to apply and submit." if res_mcq.review_only_pending else "Answer selected. Click Confirm & Submit to submit.")
            else:
                stage_note = f"[{res_mcq.failure_stage}] " if res_mcq.failure_stage else ""
                self._emit_log("ERROR", "MCQSolver", f"{stage_note}{res_mcq.error or 'MCQ solve failed.'}")
                if res_mcq.invalid_key:
                    self._emit_state(gemini_state=ConnectionState.ERROR)

    def _handle_start_auto_mcq(self) -> None:
        with self._cancel_lock:
            self._auto_mcq_start_queued = False
            if self._state.auto_mcq_running or self._state.coding_automation_running or self._coding_auto_active or self._state.autopilot_running or self._state.solver_mode != SolverMode.IDLE:
                self._emit_log("WARNING", "AutoMCQ", "Another solver operation is already running.")
                return
            self._auto_mcq_active = True

        self._cancel_all_event.clear()
        self._cancel_auto_mcq_event.clear()
        self._auto_mcq_stop_requested = False
        self._remote_stop_reason = ""

        live_tab = None if self._use_mock_browser else get_active_tab(self._browser_context)
        if not self._use_mock_browser and live_tab is None:
            err = "No active browser tab. Launch Browser first."
            self._emit_state(
                execution_status=ExecutionStatus.ERROR,
                current_operation="Error",
                failed_operations_count=self._state.failed_operations_count + 1,
                mcq_error_reason=err,
                last_error_reason=err,
            )
            self._emit_log("ERROR", "AutoMCQ", err)
            self.notification_emitted.emit("WARNING", "Browser Disconnected", "Launch Browser before starting Auto MCQ.")
            with self._cancel_lock:
                self._auto_mcq_active = False
            return

        ok_ident, verified_nxt = self._verify_portal_identity_for_automation(live_tab, kind="MCQ")
        if not ok_ident:
            with self._cancel_lock:
                self._auto_mcq_active = False
            return

        if not self._authorize_remote_feature("auto_mcq", kind="MCQ", detail="Start Auto MCQ", nxtwave_id_override=verified_nxt):
            with self._cancel_lock:
                self._auto_mcq_active = False
            return

        try:
            self._run_auto_mcq_loop()
        finally:
            with self._cancel_lock:
                self._auto_mcq_active = False

    def _run_auto_mcq_loop(self) -> None:

        if self._use_mock_browser:
            op_id = self._next_operation_id("MCQ")
            self._emit_state(
                mcq_mode=McqMode.AUTO,
                auto_mcq_running=True,
                solver_mode=SolverMode.AUTOPILOT,
                execution_status=ExecutionStatus.ANALYZING,
                current_operation="Auto MCQ (Mock)",
                current_operation_id=op_id,
                active_workflow_kind="MCQ",
                failure_stage="",
                page_type=PageType.MCQ_PRACTICE,
                mcq_error_reason="",
                coding_operation="Idle",
                coding_error_reason="",
                last_testcase_summary="",
                last_error_reason="",
                last_stop_reason="",
                pending_submit=False,
                pending_submit_kind="",
            )
            for idx in (1, 2):
                if self._should_stop_auto_mcq():
                    self._emit_state(
                        auto_mcq_running=False,
                        solver_mode=SolverMode.IDLE,
                        execution_status=ExecutionStatus.STOPPED,
                        current_operation="Stopped",
                        last_stop_reason=self._remote_stop_reason or "Auto MCQ stopped (mock).",
                    )
                    return
                status_analyzing = ExecutionStatus.ANALYZING if idx == 1 else ExecutionStatus.ANALYZING_NEXT
                self._emit_state(
                    execution_status=status_analyzing,
                    current_operation=f"Analyzing MCQ {idx}/2",
                    current_question_id=f"MOCK-Q{idx}",
                    current_question_number=f"{idx} / 2",
                    last_question_type="SINGLE-CHOICE MCQ",
                )
                time.sleep(0.03)
                if self._should_stop_auto_mcq():
                    self._emit_state(
                        auto_mcq_running=False,
                        solver_mode=SolverMode.IDLE,
                        execution_status=ExecutionStatus.STOPPED,
                        current_operation="Stopped",
                        last_stop_reason=self._remote_stop_reason or "Auto MCQ stopped before submission (mock).",
                    )
                    return
                self._emit_state(
                    execution_status=ExecutionStatus.ANSWER_SELECTED,
                    mcq_selection_result=f"[{idx}] Mock Option",
                    last_selection_result=f"[{idx}] Mock Option",
                )
                time.sleep(0.02)
                if self._should_stop_auto_mcq():
                    self._emit_state(
                        auto_mcq_running=False,
                        solver_mode=SolverMode.IDLE,
                        execution_status=ExecutionStatus.STOPPED,
                        current_operation="Stopped",
                        last_stop_reason=self._remote_stop_reason or "Auto MCQ stopped before submission (mock).",
                    )
                    return
                mcq_cnt, coding_cnt, total_s, ver_cnt, life_cnt = self._record_verified_submission("MCQ")
                self._emit_state(
                    execution_status=ExecutionStatus.SUBMITTING,
                    current_operation=f"Submitting MCQ {idx}/2",
                    mcq_solved_count=mcq_cnt,
                    coding_solved_count=coding_cnt,
                    solved_count=total_s,
                    verified_submissions_count=ver_cnt,
                    lifetime_solved_count=life_cnt,
                    mcq_submission_result="Submitted (mock)",
                    last_submission_result="Submitted (mock)",
                )
                time.sleep(0.02)
                if idx == 1:
                    self._emit_state(
                        execution_status=ExecutionStatus.WAITING_FOR_NEXT,
                        current_operation="Waiting for next question",
                    )
                    time.sleep(0.03)
            self._emit_state(
                auto_mcq_running=False,
                solver_mode=SolverMode.IDLE,
                execution_status=ExecutionStatus.COMPLETED,
                current_operation="Completed",
                last_testcase_summary="Auto MCQ practice completed (mock).",
            )
            self._emit_log("SUCCESS", "AutoMCQ", "Auto MCQ workflow completed (mock).")
            return

        tab = get_active_tab(self._browser_context)
        if tab is None:
            err = "No active browser tab. Launch Browser first."
            self._emit_state(
                execution_status=ExecutionStatus.ERROR,
                current_operation="Error",
                failed_operations_count=self._state.failed_operations_count + 1,
                mcq_error_reason=err,
                last_error_reason=err,
            )
            self._emit_log("ERROR", "AutoMCQ", err)
            self.notification_emitted.emit("WARNING", "Browser Disconnected", "Launch Browser before starting Auto MCQ.")
            return

        status = self._refresh_portal_status()
        page_type = status.page_type if status is not None else detect_page_type(tab)
        if page_type != PageType.MCQ_PRACTICE:
            err = f"Refused Auto MCQ: active page is '{page_type.value}', not MCQ Practice."
            self._emit_state(
                execution_status=ExecutionStatus.ERROR,
                current_operation="Mode Mismatch",
                failed_operations_count=self._state.failed_operations_count + 1,
                mcq_error_reason=err,
                last_error_reason=err,
            )
            self._emit_log("WARNING", "AutoMCQ", err)
            self.notification_emitted.emit("WARNING", "Page Type Mismatch", err)
            return

        op_id = self._next_operation_id("MCQ")
        self._emit_state(
            mcq_mode=McqMode.AUTO,
            auto_mcq_running=True,
            solver_mode=SolverMode.AUTOPILOT,
            execution_status=ExecutionStatus.ANALYZING,
            current_operation="Auto MCQ Running",
            current_operation_id=op_id,
            active_workflow_kind="MCQ",
            failure_stage="",
            page_type=PageType.MCQ_PRACTICE,
            mcq_error_reason="",
            coding_operation="Idle",
            coding_error_reason="",
            last_testcase_summary="",
            last_error_reason="",
            last_stop_reason="",
            mcq_submission_result="Pending",
            last_submission_result="Pending",
            pending_submit=False,
            pending_submit_kind="",
        )
        self._emit_log("INFO", "AutoMCQ", "Auto MCQ workflow started.")

        submitted_fingerprints: set[str] = set()
        prefetched_data: dict[str, Any] | None = None
        question_idx = 0

        while not self._should_stop_auto_mcq():
            # Drain any pending STOP_AUTO_MCQ / STOP_ALL_AUTOMATION / SHUTDOWN commands without blocking
            while not self._commands.empty():
                try:
                    queued = self._commands.get_nowait()
                    if queued.command == CommandType.STOP_AUTO_MCQ:
                        self._cancel_auto_mcq_event.set()
                        self._auto_mcq_stop_requested = True
                    elif queued.command == CommandType.STOP_ALL_AUTOMATION:
                        self._cancel_all_event.set()
                        self._cancel_auto_mcq_event.set()
                        self._auto_mcq_stop_requested = True
                    elif queued.command == CommandType.SHUTDOWN:
                        self._stop_requested = True
                        self._cancel_all_event.set()
                        self._cancel_auto_mcq_event.set()
                        self._auto_mcq_stop_requested = True
                except queue.Empty:
                    break

            if self._should_stop_auto_mcq():
                break

            tab = get_active_tab(self._browser_context)
            if tab is None:
                err = "Browser tab disconnected during Auto MCQ."
                self._emit_state(
                    auto_mcq_running=False,
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.ERROR,
                    current_operation="Disconnected",
                    failed_operations_count=self._state.failed_operations_count + 1,
                    mcq_error_reason=err,
                    last_error_reason=err,
                )
                self._emit_log("ERROR", "AutoMCQ", err)
                return

            if is_practice_completed(tab):
                self._emit_state(
                    auto_mcq_running=False,
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.COMPLETED,
                    current_operation="Completed",
                    page_type=PageType.PRACTICE_COMPLETED,
                    last_testcase_summary="Practice completed.",
                )
                self._emit_log("SUCCESS", "AutoMCQ", "Practice completed screen detected.")
                self.notification_emitted.emit("SUCCESS", "Auto MCQ Completed", "Practice completed.")
                return

            cur_type = detect_page_type(tab)
            if cur_type != PageType.MCQ_PRACTICE:
                err = f"Stopped: navigated onto '{cur_type.value}' instead of MCQ Practice."
                self._emit_state(
                    auto_mcq_running=False,
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.ERROR,
                    current_operation="Mode Changed",
                    page_type=cur_type,
                    failed_operations_count=self._state.failed_operations_count + 1,
                    mcq_error_reason=err,
                    last_error_reason=err,
                )
                self._emit_log("WARNING", "AutoMCQ", err)
                return

            ok_iter_ident, _ = self._verify_portal_identity_for_automation(tab, kind="MCQ")
            if not ok_iter_ident:
                return

            question_idx += 1
            op_id = self._next_operation_id("MCQ")
            self._emit_state(
                execution_status=ExecutionStatus.ANALYZING if question_idx == 1 else ExecutionStatus.ANALYZING_NEXT,
                current_operation=f"Analyzing MCQ #{question_idx}",
                current_operation_id=op_id,
                active_workflow_kind="MCQ",
                failure_stage="",
                last_testcase_summary="",
            )

            fresh_data = prefetched_data if prefetched_data is not None else extract_mcq_and_blanks(tab)
            prefetched_data = None
            fp = compute_question_fingerprint(fresh_data)

            if fp in submitted_fingerprints:
                err = "Duplicate question fingerprint detected; stopping to prevent double submission."
                self._emit_state(
                    auto_mcq_running=False,
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.ERROR,
                    current_operation="Duplicate Guard",
                    failed_operations_count=self._state.failed_operations_count + 1,
                    mcq_error_reason=err,
                    last_error_reason=err,
                )
                self._emit_log("ERROR", "AutoMCQ", err)
                return

            res = solve_mcq_or_fill_blank(
                tab,
                self._gemini,
                confirm_submit=False,
                log=lambda lvl, m: self._emit_log(lvl, "AutoMCQ", m),
                prefetched_data=fresh_data,
                should_stop=self._should_stop_auto_mcq,
            )

            if res.cancelled or self._should_stop_auto_mcq():
                break

            if not res.ok:
                err_msg = res.error or "Failed to select/verify answer"
                self._emit_state(
                    auto_mcq_running=False,
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.ERROR,
                    current_operation="Selection Failed",
                    current_question_id=fp[:10],
                    current_question_number=res.question_number or self._state.current_question_number,
                    last_question_type=res.question_type,
                    mcq_selection_result="Selection failed (not submitted)",
                    mcq_submission_result="Not submitted",
                    mcq_error_reason=err_msg,
                    mcq_diagnostics=res.diagnostics.to_dict(),
                    failure_stage=res.failure_stage or "validation",
                    coding_error_reason="",
                    last_testcase_summary="",
                    last_selection_result="Selection failed (not submitted)",
                    last_submission_result="Not submitted",
                    last_error_reason=err_msg,
                    failed_operations_count=self._state.failed_operations_count + 1,
                )
                if res.invalid_key:
                    self._emit_state(gemini_state=ConnectionState.ERROR)
                self._emit_log("ERROR", "AutoMCQ", f"Stopped without submitting: {err_msg}")
                self.notification_emitted.emit("ERROR", "Auto MCQ Stopped", err_msg)
                return

            if not has_selected_answer(tab, selected_ids=res.selected_ids, fill_values=res.fill_values):
                err_msg = "Selected answer could not be verified in DOM before submission."
                self._emit_state(
                    auto_mcq_running=False,
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.ERROR,
                    current_operation="Verification Failed",
                    current_question_id=fp[:10],
                    current_question_number=res.question_number or f"#{question_idx}",
                    last_question_type=res.question_type,
                    mcq_selection_result="Verification failed (not submitted)",
                    mcq_submission_result="Not submitted",
                    mcq_error_reason=err_msg,
                    failure_stage="dom_selection",
                    coding_error_reason="",
                    last_testcase_summary="",
                    last_selection_result="Verification failed (not submitted)",
                    last_submission_result="Not submitted",
                    last_error_reason=err_msg,
                    failed_operations_count=self._state.failed_operations_count + 1,
                )
                self._emit_log("ERROR", "AutoMCQ", err_msg)
                return

            self._emit_state(
                execution_status=ExecutionStatus.ANSWER_SELECTED,
                current_operation="Answer Verified",
                current_question_id=fp[:10],
                current_question_number=res.question_number or f"#{question_idx}",
                last_question_type=res.question_type,
                mcq_selection_result=res.selection_summary or "Selected",
                mcq_error_reason="",
                last_selection_result=res.selection_summary or "Selected",
                mcq_diagnostics=res.diagnostics.to_dict(),
                last_error_reason="",
            )

            if self._should_stop_auto_mcq():
                break

            ok_submit_ident, _ = self._verify_portal_identity_for_automation(tab, kind="MCQ")
            if not ok_submit_ident:
                return

            self._emit_state(execution_status=ExecutionStatus.SUBMITTING, current_operation="Submitting")
            submit_wait_s = min(3.5, max(0.5, self._transition_timeout_s))
            submit_poll_s = min(0.1, self._transition_poll_s)
            submitted_label, submit_err = wait_and_click_submit(
                tab,
                timeout_s=submit_wait_s,
                poll_s=submit_poll_s,
                should_stop=self._should_stop_auto_mcq,
            )
            if self._should_stop_auto_mcq():
                break
            if not submitted_label:
                err_msg = submit_err or "Submit button not found or disabled."
                self._emit_state(
                    auto_mcq_running=False,
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.ERROR,
                    current_operation="Submit Failed",
                    mcq_submission_result="Failed",
                    mcq_error_reason=err_msg,
                    last_submission_result="Failed",
                    last_error_reason=err_msg,
                    failed_operations_count=self._state.failed_operations_count + 1,
                )
                self._emit_log("ERROR", "AutoMCQ", f"{err_msg} Stopping.")
                return

            accepted, verify_msg = verify_submission_accepted(
                tab,
                previous_fingerprint=fp,
                timeout_s=submit_wait_s,
                poll_s=submit_poll_s,
                should_stop=self._should_stop_auto_mcq,
            )
            if self._should_stop_auto_mcq():
                break
            if not accepted:
                err_msg = verify_msg or "Portal did not confirm submission."
                self._emit_state(
                    auto_mcq_running=False,
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.ERROR,
                    current_operation="Submit Unverified",
                    mcq_submission_result="Unverified",
                    mcq_error_reason=err_msg,
                    last_submission_result="Unverified",
                    last_error_reason=err_msg,
                    failed_operations_count=self._state.failed_operations_count + 1,
                )
                self._emit_log("ERROR", "AutoMCQ", f"{err_msg} Stopping.")
                return

            submitted_fingerprints.add(fp)
            mcq_cnt, coding_cnt, total_s, ver_cnt, life_cnt = self._record_verified_submission("MCQ")
            self._emit_state(
                mcq_solved_count=mcq_cnt,
                coding_solved_count=coding_cnt,
                solved_count=total_s,
                verified_submissions_count=ver_cnt,
                lifetime_solved_count=life_cnt,
                mcq_submission_result=f"Submitted ({submitted_label})",
                mcq_error_reason="",
                last_submission_result=f"Submitted ({submitted_label})",
                last_error_reason="",
                execution_status=ExecutionStatus.WAITING_FOR_NEXT,
                current_operation="Waiting for next question",
            )
            self._emit_log("SUCCESS", "AutoMCQ", f"Submitted question {res.question_number or question_idx} via '{submitted_label}'; waiting for next question...")

            tr_status, next_data = wait_for_next_question(
                tab,
                previous_fingerprint=fp,
                timeout_s=self._transition_timeout_s,
                poll_s=self._transition_poll_s,
                should_stop=self._should_stop_auto_mcq,
                previous_data=fresh_data,
            )

            if tr_status == "next_loaded":
                prefetched_data = next_data
                continue
            if tr_status == "completed":
                self._emit_state(
                    auto_mcq_running=False,
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.COMPLETED,
                    current_operation="Completed",
                    page_type=PageType.PRACTICE_COMPLETED,
                )
                self._emit_log("SUCCESS", "AutoMCQ", "Practice completed.")
                self.notification_emitted.emit("SUCCESS", "Auto MCQ Completed", "All questions completed.")
                return
            if tr_status == "stopped":
                break

            err_msg = "Timed out waiting for next question."
            self._emit_state(
                auto_mcq_running=False,
                solver_mode=SolverMode.IDLE,
                execution_status=ExecutionStatus.ERROR,
                current_operation="Transition Timeout",
                mcq_error_reason=err_msg,
                last_error_reason=err_msg,
                failed_operations_count=self._state.failed_operations_count + 1,
            )
            self._emit_log("ERROR", "AutoMCQ", f"{err_msg} Stopping.")
            return

        stop_reason = (
            self._remote_stop_reason
            or ("Emergency Stop All cancelled Auto MCQ." if self._cancel_all_event.is_set() else "Auto MCQ stopped by user.")
        )
        self._emit_state(
            auto_mcq_running=False,
            solver_mode=SolverMode.IDLE,
            execution_status=ExecutionStatus.STOPPED,
            current_operation="Stopped",
            last_stop_reason=stop_reason,
        )
        self._emit_log("WARNING", "AutoMCQ", stop_reason)

    def _handle_confirm_submit(self) -> None:
        if self._should_stop_any():
            self._handle_stop_all_automation("Submission blocked after Stop All cancellation.")
            return

        if not self._state.pending_submit:
            self._emit_log("WARNING", "Solver", "No pending answer awaiting submission.")
            return

        kind = self._state.pending_submit_kind or ("CODING" if "CODING" in self._state.last_question_type else "MCQ")
        submit_feature = "single_coding" if kind == "CODING" else "single_mcq"
        live_tab = None if self._use_mock_browser else get_active_tab(self._browser_context)
        if not self._use_mock_browser and live_tab is None:
            err = "Cannot submit: browser tab disconnected."
            self._emit_state(
                execution_status=ExecutionStatus.ERROR,
                current_operation="Disconnected",
                failed_operations_count=self._state.failed_operations_count + 1,
                last_error_reason=err,
            )
            self._emit_log("ERROR", "Solver", err)
            return

        ok_ident, verified_nxt = self._verify_portal_identity_for_automation(live_tab, kind=kind)
        if not ok_ident:
            return
        if not self._authorize_remote_feature(submit_feature, kind=kind, detail="Confirm & Submit", nxtwave_id_override=verified_nxt):
            return
        self._emit_state(execution_status=ExecutionStatus.SUBMITTING, current_operation=f"Submitting {kind}")

        if self._use_mock_browser:
            self._cached_mcq_key = None
            self._cached_mcq_result = None
            mcq_cnt, coding_cnt, total_s, ver_cnt, life_cnt = self._record_verified_submission(kind)
            self._emit_state(
                pending_submit=False,
                pending_submit_kind="",
                failure_stage="",
                mcq_solved_count=mcq_cnt,
                coding_solved_count=coding_cnt,
                solved_count=total_s,
                verified_submissions_count=ver_cnt,
                lifetime_solved_count=life_cnt,
                execution_status=ExecutionStatus.COMPLETED,
                current_operation="Submitted (Mock)",
                mcq_submission_result="Submitted (mock)" if kind == "MCQ" else self._state.mcq_submission_result,
                coding_submission_result="Submitted (mock)" if kind == "CODING" else self._state.coding_submission_result,
                last_submission_result="Submitted (mock)",
                last_testcase_summary="Answer submitted (mock).",
            )
            self._emit_log("SUCCESS", "Solver", "User confirmed submission (mock).")
            self.notification_emitted.emit("SUCCESS", "Submitted", "Answer submitted (mock).")
            return

        tab = get_active_tab(self._browser_context)
        if tab is None:
            err = "Cannot submit: browser tab disconnected."
            self._emit_state(
                execution_status=ExecutionStatus.ERROR,
                current_operation="Disconnected",
                failed_operations_count=self._state.failed_operations_count + 1,
                last_error_reason=err,
            )
            self._emit_log("ERROR", "Solver", err)
            return

        if kind == "MCQ" and self._pending_review_mcq is not None:
            applied, apply_err = apply_reviewed_mcq_selection(tab, self._pending_review_mcq)
            self._pending_review_mcq = None
            if not applied:
                err_msg = apply_err or "Failed to apply reviewed selection."
                self._emit_state(
                    pending_submit=False,
                    pending_submit_kind="",
                    execution_status=ExecutionStatus.ERROR,
                    current_operation="Selection Failed",
                    failed_operations_count=self._state.failed_operations_count + 1,
                    mcq_error_reason=err_msg,
                    last_error_reason=err_msg,
                )
                self._emit_log("ERROR", "MCQSolver", err_msg)
                return

        clicked, submit_err = wait_and_click_submit(
            tab, timeout_s=2.0, poll_s=0.1, should_stop=self._should_stop_any
        )
        if self._should_stop_any():
            self._handle_stop_all_automation("Submission cancelled by Stop All.")
            return

        if clicked:
            self._cached_mcq_key = None
            self._cached_mcq_result = None
            mcq_cnt, coding_cnt, total_s, ver_cnt, life_cnt = self._record_verified_submission(kind)
            self._emit_state(
                pending_submit=False,
                pending_submit_kind="",
                failure_stage="",
                mcq_solved_count=mcq_cnt,
                coding_solved_count=coding_cnt,
                solved_count=total_s,
                verified_submissions_count=ver_cnt,
                lifetime_solved_count=life_cnt,
                execution_status=ExecutionStatus.COMPLETED,
                current_operation="Submitted",
                mcq_submission_result=f"Submitted ({clicked})" if kind == "MCQ" else self._state.mcq_submission_result,
                coding_submission_result=f"Submitted ({clicked})" if kind == "CODING" else self._state.coding_submission_result,
                last_submission_result=f"Submitted ({clicked})",
                last_error_reason="",
            )
            self._emit_log("SUCCESS", "Solver", f"User-confirmed submit clicked ('{clicked}').")
            self.notification_emitted.emit("SUCCESS", "Submitted", f"Clicked '{clicked}'.")
        else:
            err_msg = submit_err or "Submit button not found or disabled."
            self._emit_state(
                execution_status=ExecutionStatus.ERROR,
                current_operation="Submit Failed",
                failed_operations_count=self._state.failed_operations_count + 1,
                mcq_submission_result="Failed" if kind == "MCQ" else self._state.mcq_submission_result,
                coding_submission_result="Failed" if kind == "CODING" else self._state.coding_submission_result,
                mcq_error_reason=err_msg if kind == "MCQ" else self._state.mcq_error_reason,
                coding_error_reason=err_msg if kind == "CODING" else self._state.coding_error_reason,
                last_submission_result="Failed",
                last_error_reason=err_msg,
            )
            self._emit_log("ERROR", "Solver", err_msg)

    def _drain_coding_stop_signals(self) -> None:
        while not self._commands.empty():
            try:
                queued = self._commands.get_nowait()
                if queued.command == CommandType.STOP_CODING_AUTOMATION:
                    self._cancel_coding_event.set()
                elif queued.command == CommandType.STOP_ALL_AUTOMATION:
                    self._cancel_all_event.set()
                    self._cancel_coding_event.set()
                elif queued.command == CommandType.SHUTDOWN:
                    self._stop_requested = True
                    self._cancel_all_event.set()
                    self._cancel_coding_event.set()
            except queue.Empty:
                break

    def _handle_start_coding_automation(self) -> None:
        with self._cancel_lock:
            self._coding_start_queued = False
            if (
                self._coding_auto_active
                or self._state.coding_automation_running
                or self._state.auto_mcq_running
                or self._state.autopilot_running
                or self._state.solver_mode != SolverMode.IDLE
            ):
                self._emit_log("WARNING", "CodingAutomation", "Another solver operation is already running.")
                return
            self._coding_auto_active = True

        self._cancel_all_event.clear()
        self._cancel_coding_event.clear()
        self._remote_stop_reason = ""
        live_tab = None if self._use_mock_browser else get_active_tab(self._browser_context)
        if not self._use_mock_browser and live_tab is None:
            err = "No active browser tab. Launch Browser first."
            self._emit_state(
                coding_automation_running=False,
                coding_status_label="Error",
                coding_execution_state=CodingExecutionState.ERROR.value,
                execution_status=ExecutionStatus.ERROR,
                current_operation="Error",
                failed_operations_count=self._state.failed_operations_count + 1,
                coding_error_reason=err,
                last_error_reason=err,
            )
            self._emit_log("ERROR", "CodingAutomation", err)
            self.notification_emitted.emit("WARNING", "Browser Disconnected", "Launch Browser before starting Single Coding Practice.")
            with self._cancel_lock:
                self._coding_auto_active = False
            return

        ok_ident, verified_nxt = self._verify_portal_identity_for_automation(live_tab, kind="CODING")
        if not ok_ident:
            with self._cancel_lock:
                self._coding_auto_active = False
            return
        if not self._authorize_remote_feature("single_coding", kind="CODING", detail="Start Single Coding Practice", nxtwave_id_override=verified_nxt):
            with self._cancel_lock:
                self._coding_auto_active = False
            return
        try:
            self._run_coding_automation_loop()
        finally:
            with self._cancel_lock:
                self._coding_auto_active = False

    def _run_coding_automation_loop(self) -> None:
        if self._use_mock_browser:
            q_title = "Square Numbers"
            op_id = self._next_operation_id("CODING")
            self._emit_state(
                coding_automation_running=True,
                coding_status_label="Running",
                coding_execution_state=CodingExecutionState.ANALYSING.value,
                coding_case1_status="Pending",
                coding_case2_status="Pending",
                coding_internal_test_status="",
                solver_mode=SolverMode.SINGLE,
                execution_status=ExecutionStatus.ANALYZING,
                current_operation=f"Analysing: {q_title}",
                coding_operation=f"Analysing: {q_title}",
                current_operation_id=op_id,
                active_workflow_kind="CODING",
                failure_stage="",
                current_coding_question_title=q_title,
                page_type=PageType.CODING_PRACTICE,
                coding_error_reason="",
                mcq_error_reason="",
                mcq_reasoning_summary="",
                last_error_reason="",
                last_stop_reason="",
                coding_submission_result="Pending",
            )
            self._drain_coding_stop_signals()
            if self._should_stop_coding():
                self._emit_state(
                    coding_automation_running=False,
                    coding_status_label="Stopped",
                    coding_execution_state=CodingExecutionState.PAUSED.value,
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.STOPPED,
                    current_operation="Stopped",
                    last_stop_reason=self._remote_stop_reason or "Single Coding Practice stopped (mock).",
                )
                return

            self._emit_state(
                coding_execution_state=CodingExecutionState.RUNNING.value,
                current_operation=f"Running testcases: {q_title}",
                coding_testcase_result=f"Running Case 1 & Case 2 ({q_title})",
            )
            time.sleep(0.04)
            if self._should_stop_coding():
                self._emit_state(
                    coding_automation_running=False,
                    coding_status_label="Stopped",
                    coding_execution_state=CodingExecutionState.PAUSED.value,
                    solver_mode=SolverMode.IDLE,
                    execution_status=ExecutionStatus.STOPPED,
                    current_operation="Stopped",
                    last_stop_reason=self._remote_stop_reason or "Single Coding Practice stopped before submission (mock).",
                )
                return

            mcq_cnt, coding_cnt, total_s, ver_cnt, life_cnt = self._record_verified_submission("CODING")
            self._emit_state(
                coding_automation_running=False,
                coding_status_label="Completed",
                coding_execution_state=CodingExecutionState.COMPLETED.value,
                coding_case1_status="Passed",
                coding_case2_status="Passed",
                coding_internal_test_status="",
                solver_mode=SolverMode.IDLE,
                execution_status=ExecutionStatus.COMPLETED,
                current_operation="Completed",
                coding_solved_count=coding_cnt,
                mcq_solved_count=mcq_cnt,
                solved_count=total_s,
                verified_submissions_count=ver_cnt,
                lifetime_solved_count=life_cnt,
                coding_generation_result="Generated (mock)",
                coding_editor_result="Injected (mock)",
                coding_testcase_result="Case 1: Passed | Case 2: Passed (mock)",
                coding_submission_result="Accepted (mock)",
                last_submission_result="Accepted (mock)",
                last_testcase_summary="Case 1: Passed | Case 2: Passed (mock)",
            )
            self._emit_log("SUCCESS", "CodingAutomation", "Single Coding Practice completed (mock).")
            return

        tab = get_active_tab(self._browser_context)
        if tab is None:
            err = "No active browser tab. Launch Browser first."
            self._emit_state(
                coding_automation_running=False,
                coding_status_label="Error",
                coding_execution_state=CodingExecutionState.ERROR.value,
                execution_status=ExecutionStatus.ERROR,
                current_operation="Error",
                failed_operations_count=self._state.failed_operations_count + 1,
                coding_error_reason=err,
                last_error_reason=err,
            )
            self._emit_log("ERROR", "CodingAutomation", err)
            self.notification_emitted.emit("WARNING", "Browser Disconnected", "Launch Browser before starting Single Coding Practice.")
            return

        status = self._refresh_portal_status()
        if status is not None and (status.portal_state == "LOGIN_PAGE" or not status.logged_in):
            err = "Portal session expired or not logged in."
            self._emit_state(
                coding_automation_running=False,
                coding_status_label="Paused",
                coding_execution_state=CodingExecutionState.PAUSED.value,
                execution_status=ExecutionStatus.STOPPED,
                current_operation="Login Required",
                coding_error_reason=err,
                last_error_reason=err,
            )
            self._emit_log("WARNING", "CodingAutomation", err)
            return

        op_id = self._next_operation_id("CODING")
        self._emit_state(
            coding_automation_running=True,
            coding_status_label="Running",
            coding_execution_state=CodingExecutionState.DETECTING_QUESTION.value,
            coding_case1_status="—",
            coding_case2_status="—",
            coding_internal_test_status="",
            solver_mode=SolverMode.SINGLE,
            execution_status=ExecutionStatus.ANALYZING,
            current_operation="Single Coding Practice Running",
            coding_operation="Single Coding Practice Running",
            current_operation_id=op_id,
            active_workflow_kind="CODING",
            failure_stage="",
            coding_error_reason="",
            mcq_error_reason="",
            mcq_reasoning_summary="",
            last_error_reason="",
            last_stop_reason="",
            coding_submission_result="Pending",
            pending_submit=False,
            pending_submit_kind="",
        )
        self._emit_log("INFO", "CodingAutomation", "Single Coding Practice started.")
        self._run_single_coding_automation(tab)

    def _run_single_coding_automation(self, tab: Any) -> None:
        if detect_page_type(tab) != PageType.CODING_PRACTICE:
            err = "Open a Coding Practice question before running Single Coding Practice."
            self._emit_state(
                coding_automation_running=False,
                coding_status_label="Error",
                solver_mode=SolverMode.IDLE,
                execution_status=ExecutionStatus.ERROR,
                current_operation="Mode Mismatch",
                coding_error_reason=err,
                last_error_reason=err,
                failed_operations_count=self._state.failed_operations_count + 1,
            )
            self._emit_log("WARNING", "CodingAutomation", err)
            return

        meta = extract_current_coding_question_meta(tab)
        q_title = str(meta.get("title") or "").strip()
        q_keys = [
            k
            for k in (
                str(meta.get("raw_id") or "").strip(),
                str(meta.get("identifier") or "").strip(),
                str(meta.get("canonical_url") or "").strip(),
                str(meta.get("url") or "").strip(),
                q_title,
            )
            if k
        ] or ["single_coding_active"]
        if q_title:
            self._emit_state(current_coding_question_title=q_title)

        tracker = CodingQuestionStateTracker()
        tracker.begin_solving(q_keys)

        def _on_single_exec_state(st: CodingExecutionState, reason: str = "") -> None:
            if st not in (CodingExecutionState.DETECTING_QUESTION, CodingExecutionState.ANALYSING):
                tracker.transition_exec(
                    q_keys,
                    st,
                    reason=reason,
                    log=lambda lvl, m: self._emit_log(lvl, "CodingAutomation", m),
                )
            op_map = {
                CodingExecutionState.TESTS_PASSED: "Tests passed – submitting",
                CodingExecutionState.SUBMISSION_CONFIRMED: "Submission confirmed",
            }
            extra: dict[str, Any] = {}
            if st == CodingExecutionState.SUBMISSION_CONFIRMED:
                extra["coding_submission_result"] = reason or "Accepted"
            self._emit_state(
                coding_execution_state=st.value,
                current_operation=op_map.get(st, reason or st.value),
                coding_operation=op_map.get(st, reason or st.value),
                **extra,
            )

        res = solve_coding_question(
            tab,
            self._gemini,
            live_typing_mode=(self._state.typing_mode == TypingMode.LIVE),
            confirm_submit=True,
            max_attempts=3,
            should_stop=self._should_stop_coding,
            log=lambda lvl, m: self._emit_log(lvl, "CodingAutomation", m),
            state_cb=_on_single_exec_state,
        )
        if res.cancelled or self._should_stop_coding():
            stop_msg = self._remote_stop_reason or res.error or "Coding automation stopped."
            self._emit_state(
                coding_automation_running=False,
                coding_status_label="Paused",
                coding_execution_state=CodingExecutionState.PAUSED.value,
                solver_mode=SolverMode.IDLE,
                execution_status=ExecutionStatus.STOPPED if not self._remote_stop_reason else ExecutionStatus.ERROR,
                current_operation="Access Denied" if self._remote_stop_reason else "Stopped",
                last_stop_reason=stop_msg,
                coding_error_reason=self._remote_stop_reason or self._state.coding_error_reason,
                last_error_reason=self._remote_stop_reason or self._state.last_error_reason,
            )
            self._emit_log("WARNING", "CodingAutomation", stop_msg)
            return

        if res.ok and res.submitted and res.submission_verified:
            mcq_cnt, coding_cnt, total_s, ver_cnt, life_cnt = self._record_verified_submission("CODING")
            self._emit_state(
                coding_automation_running=False,
                coding_status_label="Completed",
                coding_execution_state=CodingExecutionState.COMPLETED.value,
                coding_case1_status=res.case1_status or "Passed",
                coding_case2_status=res.case2_status or "Passed",
                coding_internal_test_status=res.internal_test_status,
                solver_mode=SolverMode.IDLE,
                execution_status=ExecutionStatus.COMPLETED,
                current_operation="Completed",
                coding_operation="Completed",
                failure_stage="",
                current_coding_question_title=res.question_title or self._state.current_coding_question_title,
                coding_solved_count=coding_cnt,
                mcq_solved_count=mcq_cnt,
                solved_count=total_s,
                verified_submissions_count=ver_cnt,
                lifetime_solved_count=life_cnt,
                coding_generation_result="Generated",
                coding_editor_result=res.editor_result or "Injected",
                coding_testcase_result=f"Case 1: {res.case1_status} | Case 2: {res.case2_status}",
                coding_submission_result=res.submission_status or "Accepted",
                last_submission_result=res.submission_status or "Accepted",
                last_testcase_summary=res.summary or "All testcases passed",
                last_attempt=f"{res.attempts_used} / 3",
            )
            self._emit_log("SUCCESS", "CodingAutomation", f"Single Coding Practice completed for '{res.question_title or 'current question'}'.")
            self.notification_emitted.emit("SUCCESS", "Coding Completed", f"Submitted and verified '{res.question_title or 'Coding Practice'}'.")
            return

        err_msg = res.error or "Single Coding Practice paused due to failure."
        self._emit_state(
            coding_automation_running=False,
            coding_status_label="Paused" if (not res.invalid_key or res.ambiguous_result) else "Error",
            coding_execution_state=(CodingExecutionState.PAUSED if res.ambiguous_result else CodingExecutionState.ERROR).value,
            coding_case1_status=res.case1_status or "—",
            coding_case2_status=res.case2_status or "—",
            coding_internal_test_status=res.internal_test_status,
            solver_mode=SolverMode.IDLE,
            execution_status=ExecutionStatus.ERROR,
            current_operation="Review Required",
            coding_operation="Review Required",
            failure_stage="coding_execution",
            current_coding_question_title=res.question_title or self._state.current_coding_question_title,
            coding_generation_result="Generated" if res.generated_code else "Failed",
            coding_editor_result=res.editor_result or "Not injected",
            coding_testcase_result=res.summary or err_msg,
            coding_submission_result=res.submission_status or "Not Submitted",
            coding_error_reason=err_msg,
            last_error_reason=err_msg,
            failed_operations_count=self._state.failed_operations_count + 1,
            gemini_state=ConnectionState.ERROR if res.invalid_key else self._state.gemini_state,
        )
        self._emit_log("ERROR", "CodingAutomation", err_msg)
        self.notification_emitted.emit("WARNING", "Manual Review Required", err_msg)

    def _close_playwright(self) -> None:
        if self._browser_context is not None:
            close_browser_session(self._browser_context)
            self._browser_context = None
        self._active_browser_profile_dir = ""
        if self._playwright_cm is not None:
            try:
                self._playwright_cm.__exit__(None, None, None)
            except Exception:
                pass
            self._playwright_cm = None
            self._playwright_obj = None

    def _cleanup_resources(self) -> None:
        self._close_playwright()
        if self._state.browser_state != ConnectionState.DISCONNECTED:
            self._emit_state(
                browser_state=ConnectionState.DISCONNECTED,
                logged_in=False,
                autopilot_running=False,
                pending_submit=False,
                solver_mode=SolverMode.IDLE,
            )
