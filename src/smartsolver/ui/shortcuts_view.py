"""Keyboard Shortcuts reference view synchronized with user customizations."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from smartsolver.shortcuts import ACTION_SPECS, DEFAULT_SHORTCUTS
from smartsolver.ui.widgets import SectionCard


class ShortcutsView(QWidget):
    """Displays active global & in-app keyboard shortcuts."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        card = SectionCard("Keyboard Shortcuts")
        self._note = QLabel(
            "Global shortcuts are active across SmartSolver, Chromium, and other Windows apps. "
            "Customize them in Configuration -> Customize Shortcuts."
        )
        self._note.setProperty("muted", "true")
        self._note.setWordWrap(True)

        self._table = QTableWidget(len(ACTION_SPECS), 4)
        self._table.setHorizontalHeaderLabels(["Shortcut", "Action", "Status", "Behavior"])
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)

        self.set_shortcuts(DEFAULT_SHORTCUTS, global_enabled=True)
        self._table.resizeRowsToContents()
        self._table.setMinimumHeight(270)

        card.body_layout.addWidget(self._note)
        card.body_layout.addWidget(self._table)
        root.addWidget(card)
        root.addStretch(1)

    def set_shortcuts(
        self,
        shortcuts: dict[str, str],
        global_enabled: bool,
        conflicts: dict[str, str] | None = None,
    ) -> None:
        conflicts = conflicts or {}
        status = "ENABLED" if global_enabled else "DISABLED (in-app focus only)"
        self._note.setText(
            f"Global Windows shortcuts: {status}. Customize them in Configuration -> Customize Shortcuts."
        )
        for row, spec in enumerate(ACTION_SPECS):
            combo = shortcuts.get(spec.action_id, spec.default_shortcut)
            if spec.action_id in conflicts:
                reg_status = "Conflict (In-App / Button Active)"
            elif global_enabled:
                reg_status = "Global Active"
            else:
                reg_status = "In-App Only"
            self._table.setItem(row, 0, QTableWidgetItem(combo))
            self._table.setItem(row, 1, QTableWidgetItem(spec.label))
            self._table.setItem(row, 2, QTableWidgetItem(reg_status))
            self._table.setItem(row, 3, QTableWidgetItem(spec.description))
