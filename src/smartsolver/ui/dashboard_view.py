"""Main Dashboard view: KPIs, Execution Status, MCQ Mode selector, Browser & Coding controls."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from smartsolver.dry_run import DRY_RUN_BANNER_TEXT
from smartsolver.shortcuts import DEFAULT_SHORTCUTS
from smartsolver.state import (
    AnswerSafetyMode,
    AppState,
    ConnectionState,
    ExecutionStatus,
    McqMode,
    PageType,
    SolverMode,
)
from smartsolver.ui.widgets import MetricCard, SectionCard


class ExecutionStatusPill(QLabel):
    """Color-coded pill for solver execution status (Green / Amber / Red / Grey)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("pill", "true")
        self.setMinimumHeight(26)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.set_execution_status(ExecutionStatus.IDLE)

    def set_execution_status(self, status: ExecutionStatus) -> None:
        self.setText(status.value)
        if status in (ExecutionStatus.ANSWER_SELECTED, ExecutionStatus.COMPLETED):
            css_state = "connected"  # Green
        elif status in (
            ExecutionStatus.ANALYZING,
            ExecutionStatus.SUBMITTING,
            ExecutionStatus.WAITING_FOR_NEXT,
            ExecutionStatus.ANALYZING_NEXT,
        ):
            css_state = "connecting"  # Amber
        elif status in (ExecutionStatus.ERROR, ExecutionStatus.STOPPED):
            css_state = "error"  # Red
        else:
            css_state = "disconnected"  # Grey

        self.setProperty("pillState", css_state)
        self.style().unpolish(self)
        self.style().polish(self)


class DashboardView(QWidget):
    """Primary control center for SmartSolver."""

    launch_browser_requested = Signal()
    close_browser_requested = Signal()
    mcq_mode_selected = Signal(str)  # McqMode.value
    answer_safety_mode_selected = Signal(str)  # AnswerSafetyMode.value
    solve_mcq_requested = Signal()
    start_auto_mcq_requested = Signal()
    stop_auto_mcq_requested = Signal()
    solve_coding_requested = Signal()
    start_coding_automation_requested = Signal()
    stop_coding_automation_requested = Signal()
    confirm_submit_requested = Signal()
    toggle_typing_requested = Signal()
    stop_all_requested = Signal()

    @staticmethod
    def _configure_button(btn: QPushButton, min_height: int = 34, expanding_h: bool = True) -> None:
        btn.setMinimumHeight(min_height)
        h_policy = QSizePolicy.Policy.MinimumExpanding if expanding_h else QSizePolicy.Policy.Fixed
        btn.setSizePolicy(h_policy, QSizePolicy.Policy.Fixed)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._current_mcq_mode = McqMode.SINGLE
        self._coding_auto_running = False
        self._switch_shortcut_text = DEFAULT_SHORTCUTS["switch_mcq_mode"]
        self._toggle_auto_shortcut_text = DEFAULT_SHORTCUTS["toggle_auto_mcq"]
        self._toggle_coding_shortcut_text = DEFAULT_SHORTCUTS["toggle_coding_automation"]
        self._switch_conflicted = False
        self._toggle_auto_conflicted = False
        self._toggle_coding_conflicted = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea { background-color: transparent; border: none; }")

        container = QWidget()
        container.setStyleSheet("background-color: transparent;")
        root = QVBoxLayout(container)
        root.setContentsMargins(18, 10, 18, 10)
        root.setSpacing(8)

        self._lbl_dry_run_banner = QLabel(DRY_RUN_BANNER_TEXT)
        self._lbl_dry_run_banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_dry_run_banner.setStyleSheet(
            "background-color: #4a2d0c; color: #ffd180; border: 1px solid #d49a3a; "
            "border-radius: 6px; padding: 6px 10px; font-weight: 700; letter-spacing: 0.6px;"
        )
        self._lbl_dry_run_banner.setVisible(False)
        root.addWidget(self._lbl_dry_run_banner)

        # 1. Top KPI row
        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(10)
        self._card_solved = MetricCard("Solved Questions", "0", "Limit: Unlimited")
        self._card_question_num = MetricCard("Current Question", "—", "Last Type: None")
        self._card_model = MetricCard("Gemini Model", "gemini-2.5-flash", "Key: Not Configured")
        self._card_portal = MetricCard("Portal Identity", "Waiting...", "Channel: chrome")
        for col, card in enumerate((self._card_solved, self._card_question_num, self._card_model, self._card_portal)):
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            kpi_grid.addWidget(card, 0, col)
            kpi_grid.setColumnStretch(col, 1)
        root.addLayout(kpi_grid)

        # 2. Live Execution Status Bar
        exec_card = SectionCard("Execution Feedback")
        exec_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        exec_top = QHBoxLayout()
        exec_top.setSpacing(10)
        self._exec_pill = ExecutionStatusPill()
        self._lbl_page_type = QLabel("Page: Unknown Page")
        self._lbl_page_type.setStyleSheet("background-color: transparent; font-weight: 600;")
        self._lbl_operation = QLabel("Op: Idle")
        self._lbl_operation.setProperty("muted", "true")
        self._btn_stop_all = QPushButton(f"Stop All ({DEFAULT_SHORTCUTS['stop_all_automation']})")
        self._btn_stop_all.setProperty("variant", "danger")
        self._configure_button(self._btn_stop_all, min_height=32, expanding_h=False)
        self._btn_stop_all.clicked.connect(self.stop_all_requested)

        exec_top.addWidget(self._exec_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        exec_top.addWidget(self._lbl_page_type, 0, Qt.AlignmentFlag.AlignVCenter)
        exec_top.addWidget(self._lbl_operation, 1, Qt.AlignmentFlag.AlignVCenter)
        exec_top.addWidget(self._btn_stop_all, 0, Qt.AlignmentFlag.AlignVCenter)
        exec_card.body_layout.addLayout(exec_top)

        self._lbl_selection_result = QLabel("MCQ — Selection: None | Submit: None")
        self._lbl_selection_result.setStyleSheet("background-color: transparent; font-weight: 500;")
        self._lbl_selection_result.setWordWrap(True)

        self._lbl_submission_result = QLabel("Coding — Gen: None | Editor: None | Testcases: No run yet | Submit: None")
        self._lbl_submission_result.setProperty("muted", "true")
        self._lbl_submission_result.setWordWrap(True)

        self._lbl_detail = QLabel("Ready")
        self._lbl_detail.setProperty("muted", "true")
        self._lbl_detail.setWordWrap(True)

        self._lbl_error_reason = QLabel("")
        self._lbl_error_reason.setWordWrap(True)
        self._lbl_error_reason.setStyleSheet("background-color: transparent; color: #f87171; font-weight: 500;")
        self._lbl_error_reason.setVisible(False)
        exec_card.body_layout.addWidget(self._lbl_selection_result)
        exec_card.body_layout.addWidget(self._lbl_submission_result)
        exec_card.body_layout.addWidget(self._lbl_error_reason)
        root.addWidget(exec_card)

        # 3. Middle split: MCQ Solver (Mode Selector) | Browser & Coding Controls
        controls_row = QHBoxLayout()
        controls_row.setSpacing(12)

        # Left Card: MCQ Mode Selector & Controls
        mcq_card = SectionCard("MCQ Solver")
        mcq_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        mode_row = QHBoxLayout()
        mode_row.setSpacing(8)
        mode_lbl = QLabel("Mode:")
        mode_lbl.setProperty("muted", "true")

        self._btn_mode_single = QPushButton("Single MCQ")
        self._btn_mode_single.setCheckable(True)
        self._btn_mode_single.setChecked(True)
        self._configure_button(self._btn_mode_single, min_height=32, expanding_h=False)
        self._btn_mode_single.clicked.connect(lambda: self._on_mode_clicked(McqMode.SINGLE))

        self._btn_mode_auto = QPushButton("Auto MCQ")
        self._btn_mode_auto.setCheckable(True)
        self._configure_button(self._btn_mode_auto, min_height=32, expanding_h=False)
        self._btn_mode_auto.clicked.connect(lambda: self._on_mode_clicked(McqMode.AUTO))

        mode_row.addWidget(mode_lbl)
        mode_row.addWidget(self._btn_mode_single)
        mode_row.addWidget(self._btn_mode_auto)
        mode_row.addSpacing(8)

        safety_lbl = QLabel("Answer:")
        safety_lbl.setProperty("muted", "true")
        self._btn_safety_auto = QPushButton("Auto")
        self._btn_safety_auto.setCheckable(True)
        self._btn_safety_auto.setChecked(True)
        self._configure_button(self._btn_safety_auto, min_height=32, expanding_h=False)
        self._btn_safety_auto.clicked.connect(lambda: self._on_safety_clicked(AnswerSafetyMode.AUTOMATIC))

        self._btn_safety_review = QPushButton("Review")
        self._btn_safety_review.setCheckable(True)
        self._configure_button(self._btn_safety_review, min_height=32, expanding_h=False)
        self._btn_safety_review.clicked.connect(lambda: self._on_safety_clicked(AnswerSafetyMode.REVIEW))

        mode_row.addWidget(safety_lbl)
        mode_row.addWidget(self._btn_safety_auto)
        mode_row.addWidget(self._btn_safety_review)
        mode_row.addStretch(1)

        self._lbl_mode_hint = QLabel("Single MCQ: Solves current question and waits for Confirm & Submit.")
        self._lbl_mode_hint.setProperty("muted", "true")
        self._lbl_mode_hint.setWordWrap(True)

        self._lbl_mcq_status = QLabel("MCQ Mode: Single MCQ | Auto MCQ: Idle")
        self._lbl_mcq_status.setStyleSheet("background-color: transparent; font-weight: 600; color: #88C9A6;")
        self._lbl_mcq_status.setWordWrap(True)

        # Mode A buttons
        self._btn_solve_mcq = QPushButton("Solve Current MCQ")
        self._btn_solve_mcq.setProperty("variant", "primary")
        self._configure_button(self._btn_solve_mcq, min_height=34)
        self._btn_solve_mcq.clicked.connect(self._on_solve_mcq_clicked)

        self._btn_confirm_submit = QPushButton("Confirm && Submit")
        self._btn_confirm_submit.setProperty("variant", "primary")
        self._btn_confirm_submit.setEnabled(False)
        self._configure_button(self._btn_confirm_submit, min_height=34)
        self._btn_confirm_submit.clicked.connect(self.confirm_submit_requested)

        # Mode B buttons
        self._btn_start_auto_mcq = QPushButton(f"Start Auto MCQ ({DEFAULT_SHORTCUTS['toggle_auto_mcq']})")
        self._btn_start_auto_mcq.setProperty("variant", "primary")
        self._configure_button(self._btn_start_auto_mcq, min_height=34)
        self._btn_start_auto_mcq.clicked.connect(self.start_auto_mcq_requested)

        self._btn_stop_auto_mcq = QPushButton(f"Stop Auto MCQ ({DEFAULT_SHORTCUTS['stop_auto_mcq']})")
        self._btn_stop_auto_mcq.setProperty("variant", "danger")
        self._btn_stop_auto_mcq.setEnabled(False)
        self._configure_button(self._btn_stop_auto_mcq, min_height=34)
        self._btn_stop_auto_mcq.clicked.connect(self.stop_auto_mcq_requested)

        mcq_btns = QHBoxLayout()
        mcq_btns.setSpacing(8)
        mcq_btns.addWidget(self._btn_solve_mcq, 1)
        mcq_btns.addWidget(self._btn_confirm_submit, 1)
        mcq_btns.addWidget(self._btn_start_auto_mcq, 1)
        mcq_btns.addWidget(self._btn_stop_auto_mcq, 1)

        mcq_card.body_layout.addLayout(mode_row)
        mcq_card.body_layout.addWidget(self._lbl_mcq_status)
        mcq_card.body_layout.addWidget(self._lbl_mode_hint)
        mcq_card.body_layout.addLayout(mcq_btns)
        mcq_card.body_layout.addStretch(1)

        # Right Card: Browser & Coding Controls
        right_card = SectionCard("Browser & Coding Solver")
        right_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._lbl_browser_state = QLabel("Session: Disconnected (Not Logged In)")
        self._lbl_browser_state.setStyleSheet("background-color: transparent;")
        self._lbl_browser_state.setWordWrap(True)
        self._lbl_browser_url = QLabel("Target URL: https://learning.ccbp.in/")
        self._lbl_browser_url.setProperty("muted", "true")
        self._lbl_browser_url.setWordWrap(True)
        self._lbl_browser_url.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self._btn_launch_browser = QPushButton("Launch Browser")
        self._btn_launch_browser.setProperty("variant", "primary")
        self._configure_button(self._btn_launch_browser, min_height=34)
        self._btn_launch_browser.clicked.connect(self.launch_browser_requested)

        self._btn_close_browser = QPushButton("Stop Browser")
        self._btn_close_browser.setEnabled(False)
        self._configure_button(self._btn_close_browser, min_height=34)
        self._btn_close_browser.clicked.connect(self.close_browser_requested)

        self._btn_solve_coding = QPushButton("Solve Coding")
        self._configure_button(self._btn_solve_coding, min_height=34)
        self._btn_solve_coding.clicked.connect(self.solve_coding_requested)

        self._btn_typing_mode = QPushButton("Code Mode: Fast Keyboard Engine")
        self._configure_button(self._btn_typing_mode, min_height=34)
        self._btn_typing_mode.clicked.connect(self.toggle_typing_requested)

        right_grid = QGridLayout()
        right_grid.setSpacing(8)
        right_grid.setColumnStretch(0, 1)
        right_grid.setColumnStretch(1, 1)
        right_grid.addWidget(self._btn_launch_browser, 0, 0)
        right_grid.addWidget(self._btn_close_browser, 0, 1)
        right_grid.addWidget(self._btn_solve_coding, 1, 0)
        right_grid.addWidget(self._btn_typing_mode, 1, 1)

        right_card.body_layout.addWidget(self._lbl_browser_state)
        right_card.body_layout.addWidget(self._lbl_browser_url)
        right_card.body_layout.addLayout(right_grid)
        right_card.body_layout.addStretch(1)

        self._mcq_card = mcq_card
        self._right_card = right_card
        self._exec_card = exec_card

        controls_row.addWidget(mcq_card, 1)
        controls_row.addWidget(right_card, 1)
        root.addLayout(controls_row)

        # 4. Single Coding Practice Section
        coding_card = SectionCard("Single Coding Practice")
        coding_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        coding_header_row = QHBoxLayout()
        coding_header_row.setSpacing(8)
        self._lbl_coding_mode_status = QLabel(
            f"Mode: Single Coding Practice  |  State: IDLE  "
            f"(Start/Stop: {DEFAULT_SHORTCUTS['toggle_coding_automation']})"
        )
        self._lbl_coding_mode_status.setStyleSheet("background-color: transparent; font-weight: 600; color: #88C9A6;")
        self._lbl_coding_mode_status.setWordWrap(True)

        self._lbl_coding_status = QLabel("Status: Idle")
        self._lbl_coding_status.setProperty("pill", "true")
        self._lbl_coding_status.setProperty("pillState", "disconnected")
        self._lbl_coding_status.setMinimumHeight(26)
        self._lbl_coding_status.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        coding_header_row.addWidget(self._lbl_coding_mode_status, 1)
        coding_header_row.addWidget(self._lbl_coding_status, 0)

        self._lbl_coding_question_title = QLabel("Question: —")
        self._lbl_coding_question_title.setStyleSheet("background-color: transparent; font-weight: 500;")
        self._lbl_coding_question_title.setWordWrap(True)

        self._lbl_coding_operation = QLabel("Operation: Idle")
        self._lbl_coding_operation.setProperty("muted", "true")
        self._lbl_coding_operation.setWordWrap(True)

        self._lbl_coding_tc_and_sub = QLabel("Case 1: —  |  Case 2: —  |  Submission: None")
        self._lbl_coding_tc_and_sub.setProperty("muted", "true")
        self._lbl_coding_tc_and_sub.setWordWrap(True)

        coding_btns = QHBoxLayout()
        coding_btns.setSpacing(8)
        self._btn_start_coding_auto = QPushButton(
            f"Start Coding ({DEFAULT_SHORTCUTS['toggle_coding_automation']})"
        )
        self._btn_start_coding_auto.setProperty("variant", "primary")
        self._configure_button(self._btn_start_coding_auto, min_height=34)
        self._btn_start_coding_auto.clicked.connect(self._on_start_stop_coding_clicked)

        self._btn_stop_coding_auto = QPushButton("Stop Coding")
        self._btn_stop_coding_auto.setProperty("variant", "danger")
        self._btn_stop_coding_auto.setEnabled(False)
        self._configure_button(self._btn_stop_coding_auto, min_height=34)
        self._btn_stop_coding_auto.clicked.connect(self.stop_coding_automation_requested)

        coding_btns.addWidget(self._btn_start_coding_auto, 2)
        coding_btns.addWidget(self._btn_stop_coding_auto, 1)

        coding_card.body_layout.addLayout(coding_header_row)
        coding_card.body_layout.addWidget(self._lbl_coding_question_title)
        coding_card.body_layout.addWidget(self._lbl_coding_operation)
        coding_card.body_layout.addWidget(self._lbl_coding_tc_and_sub)
        coding_card.body_layout.addLayout(coding_btns)
        self._coding_card = coding_card

        root.addWidget(coding_card)
        root.addStretch(1)

        self._scroll.setWidget(container)
        outer.addWidget(self._scroll)

        self._sync_mode_visibility(McqMode.SINGLE)

    def _on_mode_clicked(self, mode: McqMode) -> None:
        self._sync_mode_visibility(mode)
        self.mcq_mode_selected.emit(mode.value)

    def _on_start_stop_coding_clicked(self) -> None:
        if self._coding_auto_running:
            self._btn_stop_coding_auto.setEnabled(False)
            self._lbl_coding_status.setText("Status: Stopping")
            self.stop_coding_automation_requested.emit()
        else:
            self.start_coding_automation_requested.emit()

    def _on_safety_clicked(self, mode: AnswerSafetyMode) -> None:
        is_auto = mode == AnswerSafetyMode.AUTOMATIC
        self._btn_safety_auto.setChecked(is_auto)
        self._btn_safety_review.setChecked(not is_auto)
        self.answer_safety_mode_selected.emit(mode.value)

    def _on_solve_mcq_clicked(self) -> None:
        # Immediate visual feedback before worker finishes
        self._exec_pill.set_execution_status(ExecutionStatus.ANALYZING)
        self._btn_solve_mcq.setText("Analyzing...")
        self._btn_solve_mcq.setEnabled(False)
        self.solve_mcq_requested.emit()

    def _sync_mode_visibility(self, mode: McqMode) -> None:
        self._current_mcq_mode = mode
        is_single = mode == McqMode.SINGLE
        self._btn_mode_single.setChecked(is_single)
        self._btn_mode_auto.setChecked(not is_single)

        self._btn_solve_mcq.setVisible(is_single)
        self._btn_confirm_submit.setVisible(is_single)
        self._btn_start_auto_mcq.setVisible(not is_single)
        self._btn_stop_auto_mcq.setVisible(not is_single)

        if is_single:
            self._lbl_mode_hint.setText("Single MCQ: Solves current question and waits for Confirm & Submit.")
        else:
            self._lbl_mode_hint.setText("Auto MCQ: Solves, submits automatically, and advances until completion.")

    def update_shortcuts(self, shortcuts: dict[str, str], conflicts: dict[str, str] | None = None) -> None:
        conflicts = conflicts or {}
        stop_all_sc = shortcuts.get("stop_all_automation", DEFAULT_SHORTCUTS["stop_all_automation"])
        stop_auto_sc = shortcuts.get("stop_auto_mcq", DEFAULT_SHORTCUTS["stop_auto_mcq"])
        switch_sc = shortcuts.get("switch_mcq_mode", DEFAULT_SHORTCUTS["switch_mcq_mode"])
        toggle_auto_sc = shortcuts.get("toggle_auto_mcq", DEFAULT_SHORTCUTS["toggle_auto_mcq"])
        toggle_coding_sc = shortcuts.get("toggle_coding_automation", DEFAULT_SHORTCUTS["toggle_coding_automation"])
        self._switch_shortcut_text = switch_sc
        self._toggle_auto_shortcut_text = toggle_auto_sc
        self._toggle_coding_shortcut_text = toggle_coding_sc
        self._switch_conflicted = "switch_mcq_mode" in conflicts
        self._toggle_auto_conflicted = "toggle_auto_mcq" in conflicts
        self._toggle_coding_conflicted = "toggle_coding_automation" in conflicts

        if "stop_all_automation" in conflicts:
            self._btn_stop_all.setText("Stop All (Button / In-App)")
            self._btn_stop_all.setToolTip(conflicts["stop_all_automation"])
        else:
            self._btn_stop_all.setText(f"Stop All ({stop_all_sc})")
            self._btn_stop_all.setToolTip("")
        if "stop_auto_mcq" in conflicts:
            self._btn_stop_auto_mcq.setText("Stop Auto MCQ (In-App)")
            self._btn_stop_auto_mcq.setToolTip(conflicts["stop_auto_mcq"])
        else:
            self._btn_stop_auto_mcq.setText(f"Stop Auto MCQ ({stop_auto_sc})")
            self._btn_stop_auto_mcq.setToolTip("")
        if "toggle_auto_mcq" in conflicts:
            self._btn_start_auto_mcq.setText("Start Auto MCQ (In-App)")
            self._btn_start_auto_mcq.setToolTip(conflicts["toggle_auto_mcq"])
        else:
            self._btn_start_auto_mcq.setText(f"Start Auto MCQ ({toggle_auto_sc})")
            self._btn_start_auto_mcq.setToolTip("")

        if self._switch_conflicted:
            tip = conflicts["switch_mcq_mode"]
            self._btn_mode_single.setToolTip(tip)
            self._btn_mode_auto.setToolTip(tip)
        else:
            self._btn_mode_single.setToolTip(f"Switch mode shortcut: {switch_sc}")
            self._btn_mode_auto.setToolTip(f"Switch mode shortcut: {switch_sc}")

        self._refresh_coding_start_stop_button(self._coding_auto_running, conflicts)

    def _refresh_coding_start_stop_button(
        self, running: bool, conflicts: dict[str, str] | None = None
    ) -> None:
        tip = (conflicts or {}).get("toggle_coding_automation", "")
        if running:
            label = "Stop Coding (In-App)" if self._toggle_coding_conflicted else f"Stop Coding ({self._toggle_coding_shortcut_text})"
            self._btn_start_coding_auto.setText(label)
            self._btn_start_coding_auto.setProperty("variant", "danger")
        else:
            label = "Start Coding (In-App)" if self._toggle_coding_conflicted else f"Start Coding ({self._toggle_coding_shortcut_text})"
            self._btn_start_coding_auto.setText(label)
            self._btn_start_coding_auto.setProperty("variant", "primary")
        if tip:
            self._btn_start_coding_auto.setToolTip(tip)
        self._btn_start_coding_auto.style().unpolish(self._btn_start_coding_auto)
        self._btn_start_coding_auto.style().polish(self._btn_start_coding_auto)

    def apply_state(self, state: AppState) -> None:
        self._lbl_dry_run_banner.setVisible(bool(state.dry_run))
        self._card_solved.set_value(
            str(state.solved_count),
            f"MCQ: {state.mcq_solved_count} | Coding: {state.coding_solved_count} | Lifetime: {state.lifetime_solved_count}",
        )
        self._card_question_num.set_value(
            state.current_question_number,
            f"ID: {state.current_question_id} | Verified: {state.verified_submissions_count} | Failed: {state.failed_operations_count}",
        )
        key_label = "Key: Configured" if state.has_api_key else "Key: Not Configured"
        self._card_model.set_value(state.active_model, key_label)
        lic_suffix = f" | License: {state.subscription_status}" if state.backend_url else " | License: BACKEND NOT CONFIGURED"
        self._card_portal.set_value(state.real_portal_name, f"Page: {state.page_type.value}{lic_suffix}")

        self._exec_pill.set_execution_status(state.execution_status)
        self._lbl_page_type.setText(f"Page: {state.page_type.value}")
        self._lbl_operation.setText(f"Op: {state.current_operation}")
        reason_suffix = f" | Reason: {state.mcq_reasoning_summary[:110]}" if state.mcq_reasoning_summary else ""
        self._lbl_selection_result.setText(
            f"MCQ — Selection: {state.mcq_selection_result} | Submit: {state.mcq_submission_result}{reason_suffix}"
        )
        self._lbl_submission_result.setText(
            f"Coding — Gen: {state.coding_generation_result} | Editor: {state.coding_editor_result} | "
            f"Testcases: {state.coding_testcase_result} | Submit: {state.coding_submission_result}"
        )
        if state.active_workflow_kind == "MCQ":
            op_meta = f"Op ID: {state.current_operation_id}" if state.current_operation_id else "MCQ Execution"
            stage_part = f" | Stage: {state.failure_stage}" if state.failure_stage else ""
            qtype_part = f" | Type: {state.last_question_type}" if state.last_question_type and state.last_question_type != "None" else ""
            self._lbl_detail.setText(f"{op_meta}{qtype_part}{stage_part}")
        else:
            self._lbl_detail.setText(state.last_testcase_summary)

        err_or_stop = state.last_error_reason or state.last_stop_reason
        if err_or_stop:
            prefix = "Stopped: " if (state.execution_status == ExecutionStatus.STOPPED and not state.last_error_reason) else "Error: "
            stage_tag = f"[{state.failure_stage}] " if (state.failure_stage and prefix == "Error: ") else ""
            self._lbl_error_reason.setText(f"{prefix}{stage_tag}{err_or_stop}")
            self._lbl_error_reason.setVisible(True)
        else:
            self._lbl_error_reason.clear()
            self._lbl_error_reason.setVisible(False)

        self._sync_mode_visibility(state.mcq_mode)
        if state.auto_mcq_running:
            auto_status = "Running"
        elif state.mcq_mode == McqMode.AUTO and state.execution_status in (
            ExecutionStatus.STOPPED,
            ExecutionStatus.COMPLETED,
            ExecutionStatus.ERROR,
        ):
            auto_status = state.execution_status.value.title()
        else:
            auto_status = "Idle"
        switch_hint = "Button / In-App" if self._switch_conflicted else self._switch_shortcut_text
        toggle_hint = "Button / In-App" if self._toggle_auto_conflicted else self._toggle_auto_shortcut_text
        self._lbl_mcq_status.setText(
            f"MCQ Mode: {state.mcq_mode.value}  |  Auto MCQ: {auto_status}  "
            f"(Switch: {switch_hint}, Toggle Auto: {toggle_hint})"
        )
        is_safety_auto = state.answer_safety_mode == AnswerSafetyMode.AUTOMATIC
        self._btn_safety_auto.setChecked(is_safety_auto)
        self._btn_safety_review.setChecked(not is_safety_auto)

        busy = (
            state.auto_mcq_running
            or state.coding_automation_running
            or state.autopilot_running
            or state.solver_mode != SolverMode.IDLE
        )
        connected = state.browser_state == ConnectionState.CONNECTED
        mcq_allowed = (not connected) or (state.page_type == PageType.MCQ_PRACTICE)
        coding_allowed = (not connected) or (state.page_type == PageType.CODING_PRACTICE)

        self._btn_mode_single.setEnabled(not busy)
        self._btn_mode_auto.setEnabled(not busy)
        self._btn_safety_auto.setEnabled(not busy)
        self._btn_safety_review.setEnabled(not busy)

        self._btn_solve_mcq.setText("Analyzing..." if state.execution_status == ExecutionStatus.ANALYZING and not state.auto_mcq_running else "Solve Current MCQ")
        self._btn_solve_mcq.setEnabled((not busy) and mcq_allowed)
        self._btn_confirm_submit.setEnabled(state.pending_submit and not busy)

        self._btn_start_auto_mcq.setEnabled((not busy) and mcq_allowed)
        self._btn_stop_auto_mcq.setEnabled(state.auto_mcq_running)

        self._btn_solve_coding.setEnabled((not busy) and coding_allowed)
        self._btn_typing_mode.setText(f"Code Mode: {state.typing_mode.value}")

        # Update Single Coding Practice Panel
        self._coding_auto_running = state.coding_automation_running

        c_status = state.coding_status_label or ("Running" if state.coding_automation_running else "Idle")
        self._lbl_coding_status.setText(f"Status: {c_status}")
        if c_status == "Completed":
            c_css = "connected"
        elif c_status == "Running":
            c_css = "connecting"
        elif c_status in ("Stopping", "Paused", "Stopped", "Error"):
            c_css = "error"
        else:
            c_css = "disconnected"
        self._lbl_coding_status.setProperty("pillState", c_css)
        self._lbl_coding_status.style().unpolish(self._lbl_coding_status)
        self._lbl_coding_status.style().polish(self._lbl_coding_status)

        c_tg_hint = "In-App" if self._toggle_coding_conflicted else self._toggle_coding_shortcut_text
        exec_st = getattr(state, "coding_execution_state", "IDLE") or "IDLE"
        self._lbl_coding_mode_status.setText(
            f"Mode: Single Coding Practice  |  State: {exec_st}  "
            f"(Start/Stop: {c_tg_hint})"
        )
        self._lbl_coding_question_title.setText(f"Question: {state.current_coding_question_title or '—'}")
        self._lbl_coding_operation.setText(f"Operation: {getattr(state, 'coding_operation', '') or 'Idle'}")
        c1 = getattr(state, "coding_case1_status", "—") or "—"
        c2 = getattr(state, "coding_case2_status", "—") or "—"
        it = getattr(state, "coding_internal_test_status", "") or ""
        internal_part = f"  |  Internal/default_test: {it}" if it else ""
        self._lbl_coding_tc_and_sub.setText(
            f"Case 1: {c1}  |  Case 2: {c2}{internal_part}  |  Submission: {state.coding_submission_result}"
        )

        self._refresh_coding_start_stop_button(state.coding_automation_running)
        can_toggle_coding = state.coding_automation_running or (not busy)
        self._btn_start_coding_auto.setEnabled(can_toggle_coding)
        self._btn_stop_coding_auto.setEnabled(state.coding_automation_running)

        if state.browser_state == ConnectionState.DISCONNECTED:
            login_str = "Not Logged In"
        elif state.portal_state == "PRACTICE_COMPLETED":
            login_str = "Logged In • Practice Completed"
        elif state.portal_state == "PRACTICE_ACTIVE":
            login_str = "Logged In • Practice Active"
        elif state.logged_in:
            login_str = "Logged In"
        else:
            login_str = "Login Required"
        self._lbl_browser_state.setText(f"Session: {state.browser_state.value} ({login_str})")
        self._lbl_browser_url.setText(f"Target URL: {state.active_url}")
        self._btn_launch_browser.setEnabled(
            state.browser_state in (ConnectionState.DISCONNECTED, ConnectionState.ERROR) and not busy
        )
        self._btn_close_browser.setEnabled(state.browser_state == ConnectionState.CONNECTED and not busy)
