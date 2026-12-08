"""Settings, Gemini API Configuration, and Customize Shortcuts view."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from smartsolver.desktop_shortcut import repair_desktop_shortcut
from smartsolver.shortcuts import ACTION_SPECS, DEFAULT_SHORTCUTS
from smartsolver.state import AppState, ConnectionState
from smartsolver.ui.shortcut_dialog import ShortcutCaptureDialog
from smartsolver.ui.widgets import SectionCard


class SettingsView(QWidget):
    """Gemini API key configuration, shortcut customization, profile, and feedback form."""

    api_key_submitted = Signal(str)
    settings_saved = Signal(str, str)  # user_name, cloud_endpoint
    student_login_requested = Signal(str, str, str, str)  # backend_url, email, password, nxtwave_id
    student_register_requested = Signal(str, str, str, str, str, str)  # backend_url, name, email, password, nxtwave_id, upi_ref
    student_logout_requested = Signal()
    submit_upi_requested = Signal(str)  # upi_txn_ref
    request_id_change_requested = Signal(str, str)  # new_id, reason
    refresh_access_requested = Signal()
    bug_report_submitted = Signal(str)
    shortcut_customized = Signal(str, str)  # action_id, new_combo
    shortcut_alternative_accepted = Signal(str, str)  # action_id, alt_combo
    shortcut_reset = Signal(str)  # action_id
    shortcuts_reset_all = Signal()
    global_shortcuts_toggled = Signal(bool)
    desktop_shortcut_repaired = Signal(bool, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._current_shortcuts: dict[str, str] = dict(DEFAULT_SHORTCUTS)
        self._shortcut_labels: dict[str, QLabel] = {}
        self._shortcut_status_labels: dict[str, QLabel] = {}
        self._alt_buttons: dict[str, QPushButton] = {}
        self._alt_combos: dict[str, str] = {}
        self._customize_buttons: dict[str, QPushButton] = {}
        self._reset_buttons: dict[str, QPushButton] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        outer.addWidget(scroll)

        content = QWidget()
        scroll.setWidget(content)

        root = QVBoxLayout(content)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(14)

        # 1. Gemini API Configuration
        gemini_card = SectionCard("Gemini API Configuration")
        gemini_form = QFormLayout()
        gemini_form.setSpacing(10)

        key_row = QHBoxLayout()
        self._input_api_key = QLineEdit()
        self._input_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._input_api_key.setPlaceholderText("Paste your Gemini API key (stored locally, never logged)")

        self._btn_toggle_key = QPushButton("Show")
        self._btn_toggle_key.setFixedWidth(68)
        self._btn_toggle_key.clicked.connect(self._toggle_key_visibility)

        self._btn_save_key = QPushButton("Save & Validate")
        self._btn_save_key.setProperty("variant", "primary")
        self._btn_save_key.clicked.connect(lambda: self.api_key_submitted.emit(self._input_api_key.text()))

        key_row.addWidget(self._input_api_key, 1)
        key_row.addWidget(self._btn_toggle_key)
        key_row.addWidget(self._btn_save_key)

        self._lbl_key_status = QLabel("Not configured")
        self._lbl_key_status.setStyleSheet("color: #9AA4B2; background-color: transparent;")
        self._lbl_active_model = QLabel("gemini-2.5-flash")
        self._lbl_active_model.setStyleSheet("background-color: transparent;")
        gemini_form.addRow("API Key:", key_row)
        gemini_form.addRow("Key Status:", self._lbl_key_status)
        gemini_form.addRow("Locked Model:", self._lbl_active_model)
        gemini_card.body_layout.addLayout(gemini_form)

        # 2. Customize Shortcuts
        shortcuts_card = SectionCard("Customize Shortcuts")
        sc_top = QHBoxLayout()
        self._chk_global_shortcuts = QCheckBox("Enable Global Shortcuts (active across all Windows apps)")
        self._chk_global_shortcuts.setChecked(True)
        self._chk_global_shortcuts.toggled.connect(self.global_shortcuts_toggled)

        self._btn_reset_all_shortcuts = QPushButton("Reset All to Defaults")
        self._btn_reset_all_shortcuts.clicked.connect(self.shortcuts_reset_all)

        sc_top.addWidget(self._chk_global_shortcuts, 1)
        sc_top.addWidget(self._btn_reset_all_shortcuts)
        shortcuts_card.body_layout.addLayout(sc_top)

        sc_grid = QGridLayout()
        sc_grid.setSpacing(8)
        sc_grid.setColumnStretch(0, 2)
        sc_grid.setColumnStretch(1, 2)

        for row, spec in enumerate(ACTION_SPECS):
            lbl_name = QLabel(spec.label)
            lbl_name.setStyleSheet("background-color: transparent; font-weight: 500;")

            lbl_combo = QLabel(spec.default_shortcut)
            lbl_combo.setStyleSheet(
                "background-color: #121417; border: 1px solid #2A3038; border-radius: 4px; "
                "padding: 4px 10px; color: #88C9A6; font-weight: 600;"
            )
            lbl_combo.setAlignment(Qt.AlignmentFlag.AlignCenter)

            btn_cust = QPushButton("Customize")
            btn_cust.clicked.connect(lambda _checked, sid=spec.action_id, sl=spec.label: self._open_capture_dialog(sid, sl))

            btn_rst = QPushButton("Reset to Default")
            btn_rst.clicked.connect(lambda _checked, sid=spec.action_id: self.shortcut_reset.emit(sid))

            lbl_status = QLabel("Registered")
            lbl_status.setProperty("muted", "true")
            lbl_status.setWordWrap(True)

            btn_alt = QPushButton("Use Alternative")
            btn_alt.setVisible(False)
            btn_alt.clicked.connect(
                lambda _checked, sid=spec.action_id: self._accept_alternative(sid)
            )

            sc_grid.addWidget(lbl_name, row, 0)
            sc_grid.addWidget(lbl_combo, row, 1)
            sc_grid.addWidget(btn_cust, row, 2)
            sc_grid.addWidget(btn_rst, row, 3)
            sc_grid.addWidget(lbl_status, row, 4)
            sc_grid.addWidget(btn_alt, row, 5)

            self._shortcut_labels[spec.action_id] = lbl_combo
            self._shortcut_status_labels[spec.action_id] = lbl_status
            self._alt_buttons[spec.action_id] = btn_alt
            self._customize_buttons[spec.action_id] = btn_cust
            self._reset_buttons[spec.action_id] = btn_rst

        shortcuts_card.body_layout.addLayout(sc_grid)

        desk_sc_row = QHBoxLayout()
        desk_sc_row.setSpacing(10)
        self._btn_repair_desktop_shortcut = QPushButton("Repair Desktop Shortcut")
        self._btn_repair_desktop_shortcut.setFixedWidth(185)
        self._btn_repair_desktop_shortcut.clicked.connect(self._on_repair_desktop_shortcut_clicked)
        self._lbl_desktop_shortcut_status = QLabel("Creates or repairs 'CCBP SmartSolver.lnk' on your Windows Desktop.")
        self._lbl_desktop_shortcut_status.setProperty("muted", "true")
        self._lbl_desktop_shortcut_status.setWordWrap(True)
        desk_sc_row.addWidget(self._btn_repair_desktop_shortcut)
        desk_sc_row.addWidget(self._lbl_desktop_shortcut_status, 1)
        shortcuts_card.body_layout.addLayout(desk_sc_row)

        # 3. Profile & Optional Cloud Sync
        profile_card = SectionCard("Profile & Optional Cloud Endpoint")
        profile_form = QFormLayout()
        profile_form.setSpacing(10)

        self._input_user_name = QLineEdit()
        self._input_user_name.setPlaceholderText("Enter display name")

        self._lbl_machine_id = QLabel("LOCAL-MOCK-ID")
        self._lbl_machine_id.setProperty("muted", "true")

        self._input_cloud_url = QLineEdit()
        self._input_cloud_url.setPlaceholderText("Optional Firebase RTDB URL (disabled when empty)")

        btn_save_settings = QPushButton("Save Settings")
        btn_save_settings.setFixedWidth(140)
        btn_save_settings.clicked.connect(
            lambda: self.settings_saved.emit(self._input_user_name.text(), self._input_cloud_url.text())
        )

        profile_form.addRow("User Name:", self._input_user_name)
        profile_form.addRow("Machine ID:", self._lbl_machine_id)
        profile_form.addRow("Cloud Endpoint:", self._input_cloud_url)
        profile_card.body_layout.addLayout(profile_form)
        profile_card.body_layout.addWidget(btn_save_settings)

        # 3b. SmartSolver Account & ₹100/month Subscription (Student Only — No Admin Controls)
        acct_card = SectionCard("SmartSolver Account & ₹100/month Subscription")
        acct_form = QFormLayout()
        acct_form.setSpacing(8)

        self._input_backend_url = QLineEdit()
        self._input_backend_url.setPlaceholderText("https://YOUR_PROJECT_REF.supabase.co")

        self._input_student_email = QLineEdit()
        self._input_student_email.setPlaceholderText("student@example.com")

        self._input_student_password = QLineEdit()
        self._input_student_password.setEchoMode(QLineEdit.EchoMode.Password)
        self._input_student_password.setPlaceholderText("Account password (min 8 chars)")

        self._input_nxtwave_id = QLineEdit()
        self._input_nxtwave_id.setPlaceholderText("e.g. N26MH01A033 (auto-detected & bound 1:1 to account)")

        self._input_upi_ref = QLineEdit()
        self._input_upi_ref.setPlaceholderText("Manual ₹100/month UPI Transaction Reference")

        self._lbl_subscription_info = QLabel("Status: BACKEND NOT CONFIGURED (Fail-Closed)")
        self._lbl_subscription_info.setStyleSheet("color: #f87171; background-color: transparent; font-weight: 600;")
        self._lbl_subscription_info.setWordWrap(True)

        self._lbl_payment_info = QLabel("Plan: ₹100/month UPI | Payment: None | Expiry: — | Remaining: 0 days")
        self._lbl_payment_info.setProperty("muted", "true")
        self._lbl_payment_info.setWordWrap(True)

        self._lbl_device_portal_info = QLabel("Device: Not Bound | Portal ID: Not detected")
        self._lbl_device_portal_info.setProperty("muted", "true")
        self._lbl_device_portal_info.setWordWrap(True)

        self._bound_nxtwave_id = ""
        self._last_student_authenticated = False

        acct_form.addRow("Backend HTTPS URL:", self._input_backend_url)
        acct_form.addRow("Student Email:", self._input_student_email)
        acct_form.addRow("Password:", self._input_student_password)
        acct_form.addRow("NxtWave Student ID:", self._input_nxtwave_id)
        acct_form.addRow("₹100 UPI TXN Ref:", self._input_upi_ref)
        acct_form.addRow("Access / License:", self._lbl_subscription_info)
        acct_form.addRow("Payment & Expiry:", self._lbl_payment_info)
        acct_form.addRow("Device & Portal ID:", self._lbl_device_portal_info)
        acct_card.body_layout.addLayout(acct_form)

        acct_btns = QHBoxLayout()
        acct_btns.setSpacing(8)
        self._btn_student_login = QPushButton("Sign In")
        self._btn_student_login.setProperty("variant", "primary")
        self._btn_student_login.clicked.connect(
            lambda: self.student_login_requested.emit(
                self._input_backend_url.text(),
                self._input_student_email.text(),
                self._input_student_password.text(),
                self._input_nxtwave_id.text(),
            )
        )
        self._btn_student_register = QPushButton("Register (₹100/mo UPI)")
        self._btn_student_register.clicked.connect(
            lambda: self.student_register_requested.emit(
                self._input_backend_url.text(),
                self._input_user_name.text() or "Student",
                self._input_student_email.text(),
                self._input_student_password.text(),
                self._input_nxtwave_id.text(),
                self._input_upi_ref.text(),
            )
        )
        self._btn_submit_upi = QPushButton("Submit ₹100 UPI")
        self._btn_submit_upi.clicked.connect(
            lambda: self.submit_upi_requested.emit(self._input_upi_ref.text())
        )
        self._btn_req_id_change = QPushButton("Request ID Change")
        self._btn_req_id_change.clicked.connect(self._on_request_id_change_clicked)
        self._btn_refresh_access = QPushButton("Refresh Access")
        self._btn_refresh_access.clicked.connect(self.refresh_access_requested)
        self._btn_student_logout = QPushButton("Sign Out / Switch")
        self._btn_student_logout.clicked.connect(self._on_student_logout_clicked)

        for b in (
            self._btn_student_login,
            self._btn_student_register,
            self._btn_submit_upi,
            self._btn_req_id_change,
            self._btn_refresh_access,
            self._btn_student_logout,
        ):
            acct_btns.addWidget(b)
        acct_card.body_layout.addLayout(acct_btns)

        # 4. Inline Bug Report / Feedback
        feedback_card = SectionCard("Send Feedback / Bug Report")
        self._input_bug_msg = QPlainTextEdit()
        self._input_bug_msg.setFixedHeight(78)
        self._input_bug_msg.setPlaceholderText("Describe an issue or message (replaces blocking console input)...")

        btn_send_bug = QPushButton("Send Report")
        btn_send_bug.setFixedWidth(140)
        btn_send_bug.clicked.connect(self._submit_bug_report)

        feedback_card.body_layout.addWidget(self._input_bug_msg)
        feedback_card.body_layout.addWidget(btn_send_bug)

        root.addWidget(gemini_card)
        root.addWidget(acct_card)
        root.addWidget(shortcuts_card)
        root.addWidget(profile_card)
        root.addWidget(feedback_card)
        root.addStretch(1)

    def _open_capture_dialog(self, action_id: str, action_label: str) -> None:
        dlg = ShortcutCaptureDialog(
            action_id=action_id,
            action_label=action_label,
            current_shortcut=self._current_shortcuts.get(action_id, DEFAULT_SHORTCUTS[action_id]),
            existing_shortcuts=self._current_shortcuts,
            parent=self,
        )
        if dlg.exec() == ShortcutCaptureDialog.DialogCode.Accepted and dlg.captured_shortcut:
            self.shortcut_customized.emit(action_id, dlg.captured_shortcut)

    def _accept_alternative(self, action_id: str) -> None:
        alt = self._alt_combos.get(action_id, "")
        if alt:
            self.shortcut_alternative_accepted.emit(action_id, alt)

    def _on_repair_desktop_shortcut_clicked(self) -> None:
        ok, msg = repair_desktop_shortcut()
        self._lbl_desktop_shortcut_status.setText(msg)
        self.desktop_shortcut_repaired.emit(ok, msg)

    def set_shortcuts(
        self,
        shortcuts: dict[str, str],
        global_enabled: bool,
        conflicts: dict[str, str] | None = None,
        alternatives: dict[str, str] | None = None,
    ) -> None:
        self._current_shortcuts = dict(shortcuts)
        conflicts = conflicts or {}
        alternatives = alternatives or {}
        for action_id, lbl in self._shortcut_labels.items():
            lbl.setText(self._current_shortcuts.get(action_id, DEFAULT_SHORTCUTS[action_id]))
            status_lbl = self._shortcut_status_labels.get(action_id)
            alt_btn = self._alt_buttons.get(action_id)
            if action_id in conflicts:
                alt = alternatives.get(action_id, "")
                self._alt_combos[action_id] = alt
                if status_lbl is not None:
                    status_lbl.setText(f"Conflict: {conflicts[action_id]}")
                    status_lbl.setStyleSheet("color: #f87171; background-color: transparent;")
                if alt_btn is not None:
                    alt_btn.setText(f"Use {alt}" if alt else "Use Alternative")
                    alt_btn.setVisible(bool(alt))
            else:
                self._alt_combos.pop(action_id, None)
                if status_lbl is not None:
                    status_lbl.setText("Global active" if global_enabled else "In-app only")
                    status_lbl.setStyleSheet("color: #77C499; background-color: transparent;" if global_enabled else "color: #9AA4B2; background-color: transparent;")
                if alt_btn is not None:
                    alt_btn.setVisible(False)
        self._chk_global_shortcuts.blockSignals(True)
        self._chk_global_shortcuts.setChecked(global_enabled)
        self._chk_global_shortcuts.blockSignals(False)

    def _toggle_key_visibility(self) -> None:
        is_hidden = self._input_api_key.echoMode() == QLineEdit.EchoMode.Password
        self._input_api_key.setEchoMode(
            QLineEdit.EchoMode.Normal if is_hidden else QLineEdit.EchoMode.Password
        )
        self._btn_toggle_key.setText("Hide" if is_hidden else "Show")

    def _on_request_id_change_clicked(self) -> None:
        entered = self._input_nxtwave_id.text().strip().upper()
        bound = (self._bound_nxtwave_id or "").strip().upper()
        target_id = entered
        reason = "Student requested NxtWave Student ID update"
        if not target_id or (bound and target_id == bound):
            new_id, ok_id = QInputDialog.getText(
                self,
                "Request NxtWave ID Change",
                "Enter replacement NxtWave Student ID (requires Super Admin approval):",
            )
            if not ok_id or not new_id.strip():
                return
            target_id = new_id.strip().upper()
            r_txt, ok_r = QInputDialog.getText(
                self,
                "ID Change Reason",
                "Reason for NxtWave ID change request:",
                text=reason,
            )
            if ok_r and r_txt.strip():
                reason = r_txt.strip()
        self.request_id_change_requested.emit(target_id, reason)

    def _on_student_logout_clicked(self) -> None:
        self._input_student_password.clear()
        self._input_upi_ref.clear()
        self._input_nxtwave_id.setReadOnly(False)
        self._bound_nxtwave_id = ""
        self.student_logout_requested.emit()

    def _submit_bug_report(self) -> None:
        text = self._input_bug_msg.toPlainText().strip()
        self.bug_report_submitted.emit(text)
        if text:
            self._input_bug_msg.clear()

    def apply_state(self, state: AppState) -> None:
        self._lbl_active_model.setText(state.active_model)
        if state.has_api_key:
            self._lbl_key_status.setText("Configured (encrypted locally)")
            self._lbl_key_status.setStyleSheet("color: #77C499; background-color: transparent; font-weight: 600;")
        else:
            self._lbl_key_status.setText("Not configured")
            self._lbl_key_status.setStyleSheet("color: #9AA4B2; background-color: transparent;")
        self._lbl_machine_id.setText(state.machine_id)
        if not self._input_user_name.hasFocus():
            self._input_user_name.setText(state.user_name)
        if not self._input_cloud_url.hasFocus():
            self._input_cloud_url.setText(state.cloud_endpoint)
        if not self._input_backend_url.hasFocus() and state.backend_url:
            self._input_backend_url.setText(state.backend_url)
        if not self._input_student_email.hasFocus():
            self._input_student_email.setText(state.student_email)

        is_bound = bool(state.student_authenticated and state.nxtwave_student_id)
        self._bound_nxtwave_id = (state.nxtwave_student_id or "").strip().upper()
        self._last_student_authenticated = bool(state.student_authenticated)
        self._input_nxtwave_id.setReadOnly(is_bound)
        if is_bound:
            self._input_nxtwave_id.setText(state.nxtwave_student_id)
            self._input_nxtwave_id.setToolTip(
                "Bound 1:1 to your SmartSolver account. Use 'Request ID Change' for Super Admin review."
            )
        elif not self._input_nxtwave_id.hasFocus():
            self._input_nxtwave_id.setToolTip("")
            if state.nxtwave_student_id:
                self._input_nxtwave_id.setText(state.nxtwave_student_id)
            elif state.portal_nxtwave_id and not self._input_nxtwave_id.text().strip():
                self._input_nxtwave_id.setText(state.portal_nxtwave_id)

        _STATUS_LABELS = {
            "unauthenticated": "Not Registered / Not Signed In",
            "not_registered": "Not Registered",
            "pending_payment": "Pending Payment",
            "active": "Active",
            "expired": "Expired",
            "suspended": "Suspended",
            "revoked": "Revoked",
        }
        raw_st = (state.subscription_status or "unauthenticated").strip().lower()
        clear_st = _STATUS_LABELS.get(raw_st, state.subscription_status or "Not Registered")

        if state.backend_url:
            perms = state.feature_permissions or {}
            p_str = (
                f"S-MCQ={'ON' if perms.get('single_mcq') else 'OFF'}, "
                f"Auto-MCQ={'ON' if perms.get('auto_mcq') else 'OFF'}, "
                f"Coding={'ON' if perms.get('single_coding') else 'OFF'}"
            )
            conn_str = "Backend Connected" if state.cloud_state == ConnectionState.CONNECTED else "Backend Disconnected"
            sign_str = "Student Signed In" if state.student_authenticated else "Student Signed Out"
            blk_str = f" | Reason: {state.access_block_reason}" if state.access_block_reason else ""
            self._lbl_subscription_info.setText(f"{conn_str} | {sign_str} | Status: {clear_st} | Features: {p_str}{blk_str}")
            color = "#77C499" if raw_st == "active" else ("#ffd180" if raw_st == "pending_payment" else "#f87171")
            self._lbl_subscription_info.setStyleSheet(f"color: {color}; background-color: transparent; font-weight: 600;")

            pay_raw = (state.payment_status or "none").strip().lower()
            pay_label = {
                "none": "None",
                "pending": "Pending Admin Approval",
                "approved": "Approved",
                "verified": "Approved",
                "rejected": "Rejected",
            }.get(pay_raw, pay_raw.title())
            txn_part = f" (TXN: {state.latest_upi_txn_ref})" if state.latest_upi_txn_ref else ""
            exp_part = state.subscription_expiry or "—"
            rem_part = f"{max(0, int(state.subscription_remaining_days))} day(s)"
            self._lbl_payment_info.setText(
                f"₹100/month UPI | Payment: {pay_label}{txn_part} | Expiry: {exp_part} | Remaining: {rem_part}"
            )
            self._lbl_payment_info.setStyleSheet("color: #CFD6DF; background-color: transparent;")
        else:
            self._lbl_subscription_info.setText(
                "Status: BACKEND NOT CONFIGURED (Fail-Closed — configure HTTPS backend & sign in)"
            )
            self._lbl_subscription_info.setStyleSheet("color: #f87171; background-color: transparent; font-weight: 600;")
            self._lbl_payment_info.setText("Plan: ₹100/month UPI | Payment: Unavailable (BACKEND NOT CONFIGURED)")
            self._lbl_payment_info.setStyleSheet("color: #9AA4B2; background-color: transparent;")

        if not state.device_identity_valid:
            dev_status = "Device: Identity Invalid / Tampered (Fail-Closed)"
        elif state.registered_device_id:
            if state.registered_device_id == state.machine_id:
                lbl_suffix = f" ({state.registered_device_label})" if state.registered_device_label else ""
                dev_status = f"Device: Bound to This Device [{state.registered_device_id}]{lbl_suffix}"
            else:
                dev_status = f"Device: Mismatch (Bound={state.registered_device_id}, Current={state.machine_id})"
        elif state.student_authenticated:
            dev_status = f"Device: Bound [{state.machine_id}]"
        else:
            dev_status = f"Device: Pending Binding [{state.machine_id}]"

        pending_id_note = (
            f" | Pending ID Change: {state.pending_nxtwave_student_id}"
            if state.pending_nxtwave_student_id
            else ""
        )
        portal_note = state.portal_id_status or "Not detected"
        self._lbl_device_portal_info.setText(f"{dev_status} | Portal ID: {portal_note}{pending_id_note}")
        self._lbl_device_portal_info.setStyleSheet(
            "color: #77C499; background-color: transparent;"
            if (state.device_identity_valid and (state.portal_id_verified or not state.portal_nxtwave_id))
            else "color: #f87171; background-color: transparent;"
        )
