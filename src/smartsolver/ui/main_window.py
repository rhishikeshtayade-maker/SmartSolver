"""Main application window with navigation rail, status pills, global shortcuts, and log drawer."""

from __future__ import annotations

import os
from pathlib import Path
import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from smartsolver.config import (
    LocalConfig,
    SecretProtector,
    load_local_config,
    update_config_fields,
)
from smartsolver.dry_run import DRY_RUN_BANNER_TEXT
from smartsolver.instance_lock import SingleInstanceLock
from smartsolver.shortcuts import (
    ACTION_LABELS,
    DEFAULT_SHORTCUTS,
    GlobalShortcutManager,
    Win32NativeEventFilter,
)
from smartsolver.state import AppState, CommandType, LogEntry, McqMode, make_log_entry
from smartsolver.ui.dashboard_view import DashboardView
from smartsolver.ui.logs_view import LogsView
from smartsolver.ui.settings_view import SettingsView
from smartsolver.ui.shortcuts_view import ShortcutsView
from smartsolver.ui.widgets import NotificationBanner, StatusPill
from smartsolver.worker import BotWorkerThread


class MainWindow(QMainWindow):
    """Primary desktop window for CCBP SmartSolver."""

    def __init__(
        self,
        worker: BotWorkerThread | None = None,
        shortcut_manager: GlobalShortcutManager | None = None,
        config_file: Path | None = None,
        install_native_filter: bool = True,
        secret_protector: SecretProtector | None = None,
        instance_lock: SingleInstanceLock | None = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle("CCBP SmartSolver — Desktop Studio")
        self.resize(1120, 740)
        self.setMinimumSize(940, 620)

        self._config_file = config_file
        self._secret_protector = secret_protector
        self._instance_lock = instance_lock
        self._local_config: LocalConfig = load_local_config(
            config_file=config_file, protector=secret_protector
        )
        self._worker = worker or BotWorkerThread(config_file=config_file)
        if config_file is not None and config_file.exists() and not self._worker.isRunning():
            restored_mode = McqMode.AUTO if self._local_config.mcq_mode == McqMode.AUTO.value else McqMode.SINGLE
            self._worker._state = self._worker._state.clone_with(
                mcq_mode=restored_mode,
            )
        if not self._local_config.device_identity_valid and not self._worker.isRunning() and secret_protector is not None:
            self._worker._state = self._worker._state.clone_with(
                device_identity_valid=False,
                device_identity_error=self._local_config.device_identity_error,
            )
        self._shortcut_manager = shortcut_manager or GlobalShortcutManager(parent=self)
        self._native_filter: Win32NativeEventFilter | None = None
        self._in_app_shortcuts: list[QShortcut] = []
        self._last_global_trigger_ts: dict[str, float] = {}
        self._nav_buttons: list[QPushButton] = []

        self._build_ui()
        self._connect_signals()
        self._init_shortcuts(install_native_filter=install_native_filter)
        self._on_state_changed(self._worker.current_state)

        self._worker.start()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        shell = QHBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        # Left Navigation Rail
        nav_rail = QFrame()
        nav_rail.setObjectName("NavRail")
        nav_rail.setFixedWidth(210)
        nav_layout = QVBoxLayout(nav_rail)
        nav_layout.setContentsMargins(14, 18, 14, 16)
        nav_layout.setSpacing(6)

        brand_title = QLabel("SmartSolver")
        brand_title.setObjectName("AppBrandTitle")
        brand_sub = QLabel("UI Shell • Desktop Studio")
        brand_sub.setObjectName("AppBrandSubtitle")
        nav_layout.addWidget(brand_title)
        nav_layout.addWidget(brand_sub)
        nav_layout.addSpacing(14)

        self._stack = QStackedWidget()
        self._dashboard = DashboardView()
        self._settings = SettingsView()
        self._logs_full = LogsView(compact=False)
        self._shortcuts_view = ShortcutsView()

        pages = [
            ("Dashboard", self._dashboard),
            ("Configuration", self._settings),
            ("Activity Logs", self._logs_full),
            ("Shortcuts", self._shortcuts_view),
        ]

        for idx, (label, widget) in enumerate(pages):
            self._stack.addWidget(widget)
            btn = QPushButton(label)
            btn.setProperty("nav", "true")
            btn.setCheckable(True)
            btn.clicked.connect(lambda _checked, i=idx: self._switch_page(i))
            nav_layout.addWidget(btn)
            self._nav_buttons.append(btn)

        nav_layout.addStretch(1)
        self._quit_btn = QPushButton("Quit")
        self._quit_btn.clicked.connect(self._confirm_and_quit)
        nav_layout.addWidget(self._quit_btn)

        # Right Main Content Area
        right_pane = QWidget()
        right_layout = QVBoxLayout(right_pane)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        # Top Header Bar
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_bar.setFixedHeight(52)
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(20, 8, 20, 8)
        top_layout.setSpacing(10)

        self._page_heading = QLabel("Dashboard")
        self._page_heading.setObjectName("PageHeading")

        self._dry_run_badge = QLabel(DRY_RUN_BANNER_TEXT)
        self._dry_run_badge.setStyleSheet(
            "background-color: #4a2d0c; color: #ffd180; border: 1px solid #d49a3a; "
            "border-radius: 6px; padding: 4px 10px; font-weight: 700;"
        )
        self._dry_run_badge.setVisible(False)

        self._pill_browser = StatusPill("Browser")
        self._pill_gemini = StatusPill("Gemini AI")
        self._pill_cloud = StatusPill("Cloud Sync")

        top_layout.addWidget(self._page_heading)
        top_layout.addWidget(self._dry_run_badge)
        top_layout.addStretch(1)
        top_layout.addWidget(self._pill_browser)
        top_layout.addWidget(self._pill_gemini)
        top_layout.addWidget(self._pill_cloud)

        # Inline Notification Banner
        banner_wrap = QWidget()
        banner_wrap_layout = QVBoxLayout(banner_wrap)
        banner_wrap_layout.setContentsMargins(20, 6, 20, 0)
        self._banner = NotificationBanner()
        banner_wrap_layout.addWidget(self._banner)

        # Compact Docked Log Drawer
        self._log_drawer = QFrame()
        self._log_drawer.setObjectName("LogDrawer")
        drawer_layout = QVBoxLayout(self._log_drawer)
        drawer_layout.setContentsMargins(0, 0, 0, 0)
        self._logs_compact = LogsView(compact=True)
        drawer_layout.addWidget(self._logs_compact)

        right_layout.addWidget(top_bar)
        right_layout.addWidget(banner_wrap)
        right_layout.addWidget(self._stack, 1)
        right_layout.addWidget(self._log_drawer)

        shell.addWidget(nav_rail)
        shell.addWidget(right_pane, 1)

        self._switch_page(0)

    def _connect_signals(self) -> None:
        self._worker.state_changed.connect(self._on_state_changed)
        self._worker.log_emitted.connect(self._on_log_emitted)
        self._worker.notification_emitted.connect(self._banner.show_message)

        # Dashboard -> Worker
        self._dashboard.launch_browser_requested.connect(
            lambda: self._worker.enqueue(CommandType.LAUNCH_BROWSER)
        )
        self._dashboard.close_browser_requested.connect(
            lambda: self._worker.enqueue(CommandType.CLOSE_BROWSER)
        )
        self._dashboard.mcq_mode_selected.connect(
            lambda mode_val: self._worker.enqueue(CommandType.SET_MCQ_MODE, mcq_mode=mode_val)
        )
        self._dashboard.answer_safety_mode_selected.connect(
            lambda mode_val: self._worker.enqueue(CommandType.SET_ANSWER_SAFETY_MODE, answer_safety_mode=mode_val)
        )
        self._dashboard.solve_mcq_requested.connect(
            lambda: self._worker.enqueue(CommandType.SOLVE_MCQ)
        )
        self._dashboard.start_auto_mcq_requested.connect(self._on_start_auto_mcq_requested)
        self._dashboard.stop_auto_mcq_requested.connect(
            lambda: self._worker.enqueue(CommandType.STOP_AUTO_MCQ)
        )
        self._dashboard.solve_coding_requested.connect(
            lambda: self._worker.enqueue(CommandType.SOLVE_CODING)
        )
        self._dashboard.start_coding_automation_requested.connect(
            lambda: self._worker.enqueue(CommandType.START_CODING_AUTOMATION)
        )
        self._dashboard.stop_coding_automation_requested.connect(
            lambda: self._worker.enqueue(CommandType.STOP_CODING_AUTOMATION)
        )
        self._dashboard.confirm_submit_requested.connect(
            lambda: self._worker.enqueue(CommandType.CONFIRM_SUBMIT)
        )
        self._dashboard.toggle_typing_requested.connect(
            lambda: self._worker.enqueue(CommandType.TOGGLE_TYPING)
        )
        self._dashboard.stop_all_requested.connect(
            lambda: self._worker.enqueue(CommandType.STOP_ALL_AUTOMATION, reason="Stop All button clicked")
        )

        # Settings -> Worker & Shortcuts
        self._settings.api_key_submitted.connect(
            lambda key: self._worker.enqueue(CommandType.UPDATE_API_KEY, api_key=key)
        )
        self._settings.settings_saved.connect(
            lambda user, url: self._worker.enqueue(
                CommandType.UPDATE_SETTINGS, user_name=user, cloud_endpoint=url
            )
        )
        self._settings.student_login_requested.connect(
            lambda url, email, pw, nxt_id: self._worker.enqueue(
                CommandType.STUDENT_LOGIN,
                backend_url=url,
                email=email,
                password=pw,
                nxtwave_student_id=nxt_id,
            )
        )
        self._settings.student_register_requested.connect(
            lambda url, name, email, pw, nxt_id, upi: self._worker.enqueue(
                CommandType.STUDENT_REGISTER,
                backend_url=url,
                student_name=name,
                email=email,
                password=pw,
                nxtwave_student_id=nxt_id,
                upi_txn_ref=upi,
            )
        )
        self._settings.submit_upi_requested.connect(
            lambda upi: self._worker.enqueue(
                CommandType.SUBMIT_UPI_PAYMENT,
                upi_txn_ref=upi,
                backend_url=self._settings._input_backend_url.text(),
                email=self._settings._input_student_email.text(),
                password=self._settings._input_student_password.text(),
            )
        )
        self._settings.request_id_change_requested.connect(
            lambda new_id, reason: self._worker.enqueue(
                CommandType.REQUEST_ID_CHANGE,
                new_nxtwave_student_id=new_id,
                reason=reason,
            )
        )
        self._settings.refresh_access_requested.connect(
            lambda: self._worker.enqueue(CommandType.REFRESH_ACCESS_STATUS)
        )
        self._settings.student_logout_requested.connect(
            lambda: self._worker.enqueue(CommandType.STUDENT_LOGOUT)
        )
        self._settings.bug_report_submitted.connect(
            lambda msg: self._worker.enqueue(CommandType.SEND_BUG_REPORT, message=msg)
        )
        self._settings.shortcut_customized.connect(self._on_shortcut_customized)
        self._settings.shortcut_alternative_accepted.connect(self._on_shortcut_customized)
        self._settings.shortcut_reset.connect(self._on_shortcut_reset)
        self._settings.shortcuts_reset_all.connect(self._on_shortcuts_reset_all)
        self._settings.global_shortcuts_toggled.connect(self._on_global_shortcuts_toggled)

        # Shortcut Manager -> UI/Worker dispatch
        self._shortcut_manager.shortcut_triggered.connect(
            lambda aid: self._handle_shortcut_action(aid, source="global")
        )
        self._shortcut_manager.registration_error.connect(
            lambda msg: self._on_registration_error(msg)
        )

    def _init_shortcuts(self, install_native_filter: bool) -> None:
        app = QApplication.instance()
        if install_native_filter and app is not None and os.name == "nt":
            self._native_filter = Win32NativeEventFilter(self._shortcut_manager.dispatch_hotkey_id)
            app.installNativeEventFilter(self._native_filter)

        errors = self._shortcut_manager.apply_shortcuts(
            self._local_config.shortcuts,
            enabled=self._local_config.global_shortcuts_enabled,
        )
        self._sync_shortcut_views()
        if errors:
            self._banner.show_message("WARNING", "Shortcut Registration", "; ".join(errors))

    def _sync_shortcut_views(self) -> None:
        sc = self._shortcut_manager.shortcuts
        enabled = self._shortcut_manager.enabled
        conflicts = self._shortcut_manager.conflicts
        alternatives = self._shortcut_manager.alternatives
        self._settings.set_shortcuts(
            sc,
            global_enabled=enabled,
            conflicts=conflicts,
            alternatives=alternatives,
        )
        self._shortcuts_view.set_shortcuts(sc, global_enabled=enabled, conflicts=conflicts)
        self._dashboard.update_shortcuts(sc, conflicts=conflicts)
        self._quit_btn.setText(f"Quit ({sc.get('quit_app', DEFAULT_SHORTCUTS['quit_app'])})")
        self._rebuild_in_app_shortcuts(sc)

    def _rebuild_in_app_shortcuts(self, shortcuts: dict[str, str]) -> None:
        for sc in self._in_app_shortcuts:
            sc.setEnabled(False)
            sc.deleteLater()
        self._in_app_shortcuts.clear()

        for action_id, combo in shortcuts.items():
            qsc = QShortcut(QKeySequence(combo), self)
            qsc.setContext(Qt.ShortcutContext.WindowShortcut)
            qsc.setAutoRepeat(False)
            qsc.activated.connect(lambda aid=action_id: self._handle_shortcut_action(aid, source="qshortcut"))
            self._in_app_shortcuts.append(qsc)

    def _persist_shortcuts(self) -> None:
        self._local_config.shortcuts = self._shortcut_manager.shortcuts
        self._local_config.global_shortcuts_enabled = self._shortcut_manager.enabled
        update_config_fields(
            self._config_file,
            protector=self._secret_protector,
            shortcuts=self._local_config.shortcuts,
            global_shortcuts_enabled=self._local_config.global_shortcuts_enabled,
        )

    def _on_shortcut_customized(self, action_id: str, new_combo: str) -> None:
        ok, result = self._shortcut_manager.update_single_shortcut(action_id, new_combo)
        if ok:
            self._persist_shortcuts()
            self._sync_shortcut_views()
            label = ACTION_LABELS.get(action_id, action_id)
            self._on_log_emitted(make_log_entry("SUCCESS", "Shortcuts", f"Updated '{label}' to {result}."))
            self._banner.show_message("SUCCESS", "Shortcut Updated", f"{label} -> {result}")
        else:
            self._banner.show_message("ERROR", "Shortcut Rejected", result)

    def _on_shortcut_reset(self, action_id: str) -> None:
        default_combo = DEFAULT_SHORTCUTS[action_id]
        self._on_shortcut_customized(action_id, default_combo)

    def _on_shortcuts_reset_all(self) -> None:
        errors = self._shortcut_manager.apply_shortcuts(
            DEFAULT_SHORTCUTS, enabled=self._shortcut_manager.enabled
        )
        self._persist_shortcuts()
        self._sync_shortcut_views()
        if errors:
            self._banner.show_message("WARNING", "Shortcut Reset", "; ".join(errors))
        else:
            self._on_log_emitted(make_log_entry("INFO", "Shortcuts", "Reset all shortcuts to defaults."))
            self._banner.show_message("SUCCESS", "Shortcuts Reset", "All shortcuts restored to defaults.")

    def _on_global_shortcuts_toggled(self, enabled: bool) -> None:
        errors = self._shortcut_manager.set_enabled(enabled)
        self._persist_shortcuts()
        self._sync_shortcut_views()
        state_str = "enabled" if enabled else "disabled"
        self._on_log_emitted(make_log_entry("INFO", "Shortcuts", f"Global shortcuts {state_str}."))
        if errors:
            self._banner.show_message("WARNING", "Shortcut Registration", "; ".join(errors))

    def _on_registration_error(self, message: str) -> None:
        self._on_log_emitted(make_log_entry("WARNING", "Shortcuts", message))
        self._banner.show_message("WARNING", "Shortcut Registration", message)

    def _handle_shortcut_action(self, action_id: str, source: str = "direct") -> None:
        now = time.monotonic()
        if source == "global":
            self._last_global_trigger_ts[action_id] = now
        elif source == "qshortcut":
            if (now - self._last_global_trigger_ts.get(action_id, 0.0)) < 0.08:
                return

        if action_id == "solve_current":
            self._worker.enqueue(CommandType.SINGLE_SOLVE)
        elif action_id == "switch_mcq_mode":
            self._worker.enqueue(CommandType.TOGGLE_MCQ_MODE)
        elif action_id == "toggle_auto_mcq":
            if self._worker.current_state.auto_mcq_running:
                self._dashboard._btn_stop_auto_mcq.setEnabled(False)
                self._dashboard._lbl_operation.setText("Op: Stopping Auto MCQ...")
            self._worker.enqueue(CommandType.TOGGLE_AUTO_MCQ, reason="Toggle Auto MCQ shortcut pressed")
        elif action_id == "toggle_coding_automation":
            if self._worker.current_state.coding_automation_running:
                self._dashboard._btn_stop_coding_auto.setEnabled(False)
                self._dashboard._lbl_coding_status.setText("Status: Stopping")
                self._dashboard._lbl_operation.setText("Op: Stopping Single Coding Practice...")
            self._worker.enqueue(CommandType.TOGGLE_CODING_AUTOMATION, reason="Toggle Single Coding Practice shortcut pressed")
        elif action_id == "toggle_autopilot":
            self._worker.enqueue(CommandType.TOGGLE_AUTOPILOT)
        elif action_id == "stop_auto_mcq":
            self._worker.enqueue(CommandType.STOP_AUTO_MCQ, reason="Stop Auto MCQ shortcut pressed")
        elif action_id == "stop_all_automation":
            self._worker.enqueue(CommandType.STOP_ALL_AUTOMATION, reason="Emergency Stop All shortcut pressed")
        elif action_id == "toggle_typing":
            self._worker.enqueue(CommandType.TOGGLE_TYPING)
        elif action_id == "open_bug_report":
            self._switch_page(1)
        elif action_id == "open_gemini_settings":
            self._switch_page(1)
        elif action_id == "quit_app":
            self._confirm_and_quit()

    def _ask_auto_mcq_confirmation(self) -> bool:
        reply = QMessageBox.question(
            self,
            "Confirm Auto MCQ Mode",
            "Auto MCQ will automatically select answers, submit each MCQ, and advance to the next question until practice completes or you click Stop Auto MCQ.\n\nDo you want to start Auto MCQ?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _on_start_auto_mcq_requested(self) -> None:
        if self._ask_auto_mcq_confirmation():
            self._worker.enqueue(CommandType.START_AUTO_MCQ)

    def _ask_quit_confirmation(self) -> bool:
        reply = QMessageBox.question(
            self,
            "Confirm Quit",
            "Are you sure you want to quit CCBP SmartSolver?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _confirm_and_quit(self) -> None:
        if self._ask_quit_confirmation():
            self.close()

    def _switch_page(self, index: int) -> None:
        self._stack.setCurrentIndex(index)
        titles = ["Dashboard", "Configuration", "Activity Logs", "Keyboard Shortcuts"]
        self._page_heading.setText(titles[index])
        for i, btn in enumerate(self._nav_buttons):
            btn.setChecked(i == index)
        self._log_drawer.setVisible(index != 2)

    def _on_state_changed(self, state: AppState) -> None:
        self._dry_run_badge.setVisible(bool(state.dry_run))
        self._pill_browser.set_state(state.browser_state)
        self._pill_gemini.set_state(state.gemini_state)
        self._pill_cloud.set_state(state.cloud_state)
        self._dashboard.apply_state(state)
        self._settings.apply_state(state)
        self._logs_compact.set_diagnostics(state.mcq_diagnostics)
        self._logs_full.set_diagnostics(state.mcq_diagnostics)

    def _on_log_emitted(self, entry: LogEntry) -> None:
        self._logs_compact.append_entry(entry)
        self._logs_full.append_entry(entry)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._shortcut_manager.unregister_all()
        app = QApplication.instance()
        if app is not None and self._native_filter is not None:
            app.removeNativeEventFilter(self._native_filter)
            self._native_filter = None

        if self._worker.isRunning():
            self._worker.request_shutdown()
            self._worker.wait(3000)
        if self._instance_lock is not None:
            self._instance_lock.release()
            self._instance_lock = None
        super().closeEvent(event)
