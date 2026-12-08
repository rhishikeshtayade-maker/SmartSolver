"""Activity & Execution Logs view with level filtering and copy support."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from smartsolver.state import LogEntry


class LogsView(QWidget):
    """Filterable execution log viewer (non-destructive, replaces os.system('cls'))."""

    MAX_LOG_ENTRIES = 500

    def __init__(self, compact: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._entries: list[LogEntry] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(16 if compact else 20, 8 if compact else 18, 16 if compact else 20, 10 if compact else 16)
        root.setSpacing(8)

        toolbar = QHBoxLayout()
        title = QLabel("Activity & Execution Logs")
        title.setProperty("sectionHeader", "true")

        self._filter = QComboBox()
        self._filter.addItems(["ALL", "INFO", "SUCCESS", "WARNING", "ERROR"])
        self._filter.currentTextChanged.connect(self._refresh)

        btn_copy = QPushButton("Copy")
        btn_copy.setFixedWidth(72)
        btn_copy.clicked.connect(self._copy_logs)

        btn_clear = QPushButton("Clear")
        btn_clear.setFixedWidth(72)
        btn_clear.clicked.connect(self.clear_logs)

        self._btn_diag = QPushButton("Diagnostics ▸")
        self._btn_diag.setCheckable(True)
        self._btn_diag.clicked.connect(self._toggle_diagnostics)

        toolbar.addWidget(title)
        toolbar.addStretch(1)
        toolbar.addWidget(self._btn_diag)
        toolbar.addWidget(QLabel("Level:"))
        toolbar.addWidget(self._filter)
        toolbar.addWidget(btn_copy)
        toolbar.addWidget(btn_clear)

        self._diag_panel = QPlainTextEdit()
        self._diag_panel.setReadOnly(True)
        self._diag_panel.setVisible(False)
        self._diag_panel.setFixedHeight(84 if compact else 140)
        self._diag_panel.setPlainText("Question completeness diagnostics: No MCQ run yet.")

        self._editor = QPlainTextEdit()
        self._editor.setReadOnly(True)
        if compact:
            self._editor.setFixedHeight(105)

        root.addLayout(toolbar)
        root.addWidget(self._diag_panel)
        root.addWidget(self._editor, 1)

    def _toggle_diagnostics(self, checked: bool) -> None:
        self._btn_diag.setText("Diagnostics ▾" if checked else "Diagnostics ▸")
        self._diag_panel.setVisible(checked)

    def set_diagnostics(self, diag: dict) -> None:
        if not diag:
            return
        lines = [
            f"Original Length: {diag.get('raw_question_length', 0)} chars | Prompt Length: {diag.get('prompt_question_length', 0)} chars",
            f"Paragraphs: {diag.get('paragraph_count', 0)} | Code Blocks: {diag.get('code_block_count', 0)} | Tables: {diag.get('table_count', 0)} | Options: {diag.get('option_count', 0)}",
            f"Extraction Complete: {diag.get('extraction_complete', False)} | Truncated: {diag.get('truncated', False)} | Context Limit Reached: {diag.get('context_limit_reached', False)}",
            f"Model: {diag.get('gemini_model', '') or 'N/A'} | Request: {diag.get('gemini_request_status', '')} | Validation: {diag.get('validation_status', '')}",
        ]
        self._diag_panel.setPlainText("\n".join(lines))

    def append_entry(self, entry: LogEntry) -> None:
        self._entries.append(entry)
        if len(self._entries) > self.MAX_LOG_ENTRIES:
            self._entries = self._entries[-self.MAX_LOG_ENTRIES :]
            self._refresh()
            return
        current_filter = self._filter.currentText()
        if current_filter in ("ALL", entry.level):
            self._editor.appendPlainText(self._format(entry))
            sb = self._editor.verticalScrollBar()
            if sb is not None:
                sb.setValue(sb.maximum())

    def clear_logs(self) -> None:
        self._entries.clear()
        self._editor.clear()

    def set_filter(self, level: str) -> None:
        idx = self._filter.findText(level.upper())
        if idx >= 0:
            self._filter.setCurrentIndex(idx)

    def visible_text(self) -> str:
        return self._editor.toPlainText()

    def _refresh(self) -> None:
        current_filter = self._filter.currentText()
        lines = [
            self._format(e)
            for e in self._entries
            if current_filter == "ALL" or e.level == current_filter
        ]
        self._editor.setPlainText("\n".join(lines))

    def _copy_logs(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._editor.toPlainText())

    @staticmethod
    def _format(entry: LogEntry) -> str:
        return f"[{entry.timestamp}] [{entry.level}] [{entry.source}] {entry.message}"
