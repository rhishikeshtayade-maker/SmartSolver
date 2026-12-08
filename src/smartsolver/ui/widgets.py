"""Reusable PySide6 UI components for SmartSolver."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from smartsolver.state import ConnectionState


class StatusPill(QLabel):
    """Compact status indicator pill."""

    def __init__(self, prefix: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._prefix = prefix
        self.setProperty("pill", "true")
        self.set_state(ConnectionState.DISCONNECTED)

    def set_state(self, state: ConnectionState) -> None:
        self.setText(f"{self._prefix}: {state.value}")
        if state == ConnectionState.CONNECTED:
            css_state = "connected"
        elif state == ConnectionState.CONNECTING:
            css_state = "connecting"
        elif state in (ConnectionState.ERROR, ConnectionState.BLOCKED):
            css_state = "error"
        else:
            css_state = "disconnected"
        self.setProperty("pillState", css_state)
        self.style().unpolish(self)
        self.style().polish(self)


class MetricCard(QFrame):
    """Dashboard KPI card."""

    def __init__(self, title: str, initial_value: str, subtitle: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("card", "true")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(2)

        self._title = QLabel(title)
        self._title.setProperty("cardTitle", "true")

        self._value = QLabel(initial_value)
        self._value.setProperty("metricValue", "true")

        self._subtitle = QLabel(subtitle)
        self._subtitle.setProperty("muted", "true")

        layout.addWidget(self._title)
        layout.addWidget(self._value)
        layout.addWidget(self._subtitle)

    def set_value(self, value: str, subtitle: str | None = None) -> None:
        self._value.setText(value)
        if subtitle is not None:
            self._subtitle.setText(subtitle)


class SectionCard(QFrame):
    """Titled container card."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("card", "true")
        self.body_layout = QVBoxLayout(self)
        self.body_layout.setContentsMargins(14, 10, 14, 10)
        self.body_layout.setSpacing(6)

        header = QLabel(title)
        header.setProperty("sectionHeader", "true")
        self.body_layout.addWidget(header)


class NotificationBanner(QFrame):
    """Non-blocking inline notification banner replacing Win32 MessageBoxW popups."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("NotificationBanner")
        self.setVisible(False)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)

        self._label = QLabel("")
        self._label.setWordWrap(True)
        self._label.setStyleSheet("background-color: transparent;")

        dismiss_btn = QPushButton("Dismiss")
        dismiss_btn.setFixedWidth(76)
        dismiss_btn.clicked.connect(self.hide)

        layout.addWidget(self._label, 1)
        layout.addWidget(dismiss_btn, 0, Qt.AlignmentFlag.AlignRight)

    def show_message(self, level: str, title: str, message: str) -> None:
        norm_level = level.upper() if level.upper() in {"SUCCESS", "WARNING", "ERROR", "INFO"} else "INFO"
        self.setProperty("level", norm_level)
        self._label.setText(f"[{title}] {message}")
        self.style().unpolish(self)
        self.style().polish(self)
        self.setVisible(True)
