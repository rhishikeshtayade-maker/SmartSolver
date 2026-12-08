"""Dialog for capturing and validating a custom keyboard shortcut."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from smartsolver.shortcuts import validate_shortcut


_QT_SPECIAL_KEYS: dict[int, str] = {
    Qt.Key.Key_Space: "Space",
    Qt.Key.Key_Return: "Enter",
    Qt.Key.Key_Enter: "Enter",
    Qt.Key.Key_Tab: "Tab",
    Qt.Key.Key_Backspace: "Backspace",
    Qt.Key.Key_Delete: "Delete",
    Qt.Key.Key_Insert: "Insert",
    Qt.Key.Key_Home: "Home",
    Qt.Key.Key_End: "End",
    Qt.Key.Key_PageUp: "PageUp",
    Qt.Key.Key_PageDown: "PageDown",
    Qt.Key.Key_Up: "Up",
    Qt.Key.Key_Down: "Down",
    Qt.Key.Key_Left: "Left",
    Qt.Key.Key_Right: "Right",
    Qt.Key.Key_Escape: "Escape",
    **{getattr(Qt.Key, f"Key_F{i}"): f"F{i}" for i in range(1, 13)},
}

_MODIFIER_ONLY_KEYS = {
    Qt.Key.Key_Control,
    Qt.Key.Key_Shift,
    Qt.Key.Key_Alt,
    Qt.Key.Key_Meta,
    Qt.Key.Key_AltGr,
}


def format_qt_key_event(event: QKeyEvent) -> str:
    """Convert a Qt `QKeyEvent` into a normalized shortcut candidate string."""
    key = event.key()
    if key in _MODIFIER_ONLY_KEYS or key == 0:
        return ""

    mods = event.modifiers()
    parts: list[str] = []
    if mods & Qt.KeyboardModifier.MetaModifier:
        parts.append("Win")
    if mods & Qt.KeyboardModifier.ControlModifier:
        parts.append("Ctrl")
    if mods & Qt.KeyboardModifier.AltModifier:
        parts.append("Alt")
    if mods & Qt.KeyboardModifier.ShiftModifier:
        parts.append("Shift")

    if key in _QT_SPECIAL_KEYS:
        key_name = _QT_SPECIAL_KEYS[key]
    elif Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
        key_name = chr(key)
    elif Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
        key_name = chr(key)
    else:
        txt = event.text().strip()
        key_name = txt.upper() if len(txt) == 1 and txt.isalnum() else ""

    if not key_name:
        return ""
    parts.append(key_name)
    return "+".join(parts)


class ShortcutCaptureDialog(QDialog):
    """Modal dialog that captures a key combination and validates conflicts."""

    def __init__(
        self,
        action_id: str,
        action_label: str,
        current_shortcut: str,
        existing_shortcuts: dict[str, str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._action_id = action_id
        self._existing = dict(existing_shortcuts)
        self._captured_shortcut: str = ""

        self.setWindowTitle(f"Customize Shortcut — {action_label}")
        self.setModal(True)
        self.setFixedWidth(420)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        prompt = QLabel(
            f"Press your desired key combination for <b>{action_label}</b>.\n"
            "At least one modifier (Ctrl, Alt, or Shift) is required."
        )
        prompt.setWordWrap(True)

        self._preview = QLabel(f"Current: {current_shortcut}")
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview.setStyleSheet(
            "background-color: #181B20; border: 1px solid #2F3640; border-radius: 6px; "
            "padding: 12px; font-size: 15px; font-weight: 600;"
        )

        self._status = QLabel("Waiting for key press...")
        self._status.setWordWrap(True)
        self._status.setProperty("muted", "true")

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self._btn_cancel = QPushButton("Cancel")
        self._btn_cancel.clicked.connect(self.reject)

        self._btn_save = QPushButton("Save")
        self._btn_save.setProperty("variant", "primary")
        self._btn_save.setEnabled(False)
        self._btn_save.clicked.connect(self.accept)

        btn_row.addWidget(self._btn_cancel)
        btn_row.addWidget(self._btn_save)

        layout.addWidget(prompt)
        layout.addWidget(self._preview)
        layout.addWidget(self._status)
        layout.addLayout(btn_row)

    @property
    def captured_shortcut(self) -> str:
        return self._captured_shortcut

    def apply_candidate(self, combo: str) -> bool:
        """Validate a captured combination and update dialog state."""
        ok, msg = validate_shortcut(combo, action_id=self._action_id, existing=self._existing)
        if ok:
            self._captured_shortcut = msg
            self._preview.setText(msg)
            self._status.setText("Valid combination. Click Save to apply.")
            self._status.setStyleSheet("color: #77C499; background-color: transparent;")
            self._btn_save.setEnabled(True)
            return True

        self._captured_shortcut = ""
        self._preview.setText(combo or "Unsupported")
        self._status.setText(msg)
        self._status.setStyleSheet("color: #E07A7A; background-color: transparent;")
        self._btn_save.setEnabled(False)
        return False

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        combo = format_qt_key_event(event)
        if combo:
            self.apply_candidate(combo)
        event.accept()
