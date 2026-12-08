"""Global keyboard shortcut validation, persistence sanitization, and Win32 registration."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os
from typing import Callable, Protocol

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Signal


@dataclass(frozen=True)
class ShortcutActionSpec:
    action_id: str
    label: str
    default_shortcut: str
    description: str


ACTION_SPECS: tuple[ShortcutActionSpec, ...] = (
    ShortcutActionSpec("solve_current", "Solve Current Question", "Ctrl+Shift+Z", "Runs single-page MCQ or coding solve (no auto-submit)"),
    ShortcutActionSpec("switch_mcq_mode", "Switch Single / Auto MCQ", "Ctrl+Shift+M", "Switches between Single MCQ and Auto MCQ modes without starting/stopping automation"),
    ShortcutActionSpec("toggle_auto_mcq", "Start / Stop Auto MCQ", "Ctrl+Shift+A", "Starts Auto MCQ if idle, or stops it immediately if running"),
    ShortcutActionSpec("stop_auto_mcq", "Stop Auto MCQ", "Ctrl+Shift+V", "Stops only the Auto MCQ loop without closing browser"),
    ShortcutActionSpec("toggle_coding_automation", "Start / Stop Single Coding Practice", "Ctrl+Shift+G", "Starts Single Coding Practice if idle, or stops it immediately if running"),
    ShortcutActionSpec("stop_all_automation", "Emergency Stop All", "Ctrl+Shift+X", "Immediately cancels all running or queued automation"),
    ShortcutActionSpec("toggle_typing", "Instant / Live Typing", "Ctrl+Shift+T", "Switches Fast Keyboard Engine vs Live Human Typing"),
    ShortcutActionSpec("open_bug_report", "Open Bug Report", "Ctrl+Shift+B", "Opens Configuration feedback form"),
    ShortcutActionSpec("open_gemini_settings", "Open Gemini API Settings", "Ctrl+Shift+K", "Opens Gemini API key configuration"),
    ShortcutActionSpec("quit_app", "Quit Application", "Ctrl+Shift+Q", "Prompts for confirmation and exits"),
)

DEFAULT_SHORTCUTS: dict[str, str] = {s.action_id: s.default_shortcut for s in ACTION_SPECS}
ACTION_LABELS: dict[str, str] = {s.action_id: s.label for s in ACTION_SPECS}

SAFE_FALLBACK_CANDIDATES: dict[str, tuple[str, ...]] = {
    "stop_all_automation": ("Ctrl+Alt+X", "Ctrl+Shift+End", "Ctrl+Alt+F12", "Ctrl+Shift+F12"),
    "switch_mcq_mode": ("Ctrl+Alt+M", "Ctrl+Alt+F7", "Ctrl+Shift+F7"),
    "toggle_auto_mcq": ("Ctrl+Alt+A", "Ctrl+Alt+P", "Ctrl+Alt+F8"),
    "stop_auto_mcq": ("Ctrl+Alt+V", "Ctrl+Shift+Pause", "Ctrl+Alt+F11"),
    "toggle_coding_automation": ("Ctrl+Alt+G", "Ctrl+Alt+F2", "Ctrl+Shift+F2"),
    "solve_current": ("Ctrl+Alt+Z", "Ctrl+Shift+S", "Ctrl+Alt+F9"),
    "toggle_typing": ("Ctrl+Alt+T", "Ctrl+Alt+F10", "Ctrl+Shift+F9"),
    "open_bug_report": ("Ctrl+Alt+B", "Ctrl+Alt+F6"),
    "open_gemini_settings": ("Ctrl+Alt+K", "Ctrl+Alt+F5"),
    "quit_app": ("Ctrl+Alt+Q", "Ctrl+Alt+F4"),  # Note: Ctrl+Alt+F4 validated separately
}
_GENERAL_FALLBACK_POOL: tuple[str, ...] = (
    "Ctrl+Alt+F10",
    "Ctrl+Alt+F11",
    "Ctrl+Alt+F12",
    "Ctrl+Shift+F10",
    "Ctrl+Shift+F11",
    "Ctrl+Shift+F12",
    "Ctrl+Alt+1",
    "Ctrl+Alt+2",
    "Ctrl+Alt+3",
)

_MODIFIER_ORDER = ("Ctrl", "Alt", "Shift")
_MODIFIER_ALIASES = {
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "alt": "Alt",
    "shift": "Shift",
}
_DANGEROUS_SHORTCUTS = {
    "Ctrl+Alt+Delete",
    "Ctrl+Alt+Del",
    "Ctrl+Shift+Escape",
    "Ctrl+Shift+Esc",
    "Alt+F4",
    "Alt+Tab",
    "Alt+Escape",
    "Alt+Esc",
    "Ctrl+Alt+Tab",
}

_SUPPORTED_SPECIAL_KEYS: dict[str, int] = {
    "Space": 0x20,
    "Enter": 0x0D,
    "Return": 0x0D,
    "Tab": 0x09,
    "Backspace": 0x08,
    "Delete": 0x2E,
    "Del": 0x2E,
    "Insert": 0x2D,
    "Home": 0x24,
    "End": 0x23,
    "PageUp": 0x21,
    "PageDown": 0x22,
    "Up": 0x26,
    "Down": 0x28,
    "Left": 0x25,
    "Right": 0x27,
    "Escape": 0x1B,
    "Esc": 0x1B,
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
}


def _canonical_key_name(raw_key: str) -> str | None:
    k = raw_key.strip()
    if not k:
        return None
    if len(k) == 1 and k.isalnum():
        return k.upper()
    for special in _SUPPORTED_SPECIAL_KEYS:
        if k.lower() == special.lower():
            if special == "Return":
                return "Enter"
            if special == "Del":
                return "Delete"
            if special == "Esc":
                return "Escape"
            return special
    return None


def normalize_shortcut(combo: str) -> str:
    """Normalize a shortcut string into canonical `Ctrl+Alt+Shift+Key` form."""
    parts = [p.strip() for p in combo.split("+") if p.strip()]
    mods: set[str] = set()
    key_part: str | None = None

    for part in parts:
        low = part.lower()
        if low in _MODIFIER_ALIASES:
            mods.add(_MODIFIER_ALIASES[low])
        elif low in ("win", "meta", "super", "cmd"):
            return ""  # Windows/Meta modifier is unsupported for custom hotkeys
        else:
            if key_part is not None:
                return ""  # Multiple non-modifier keys invalid
            key_part = _canonical_key_name(part)
            if key_part is None:
                return ""

    if not mods or not key_part:
        return ""

    ordered_mods = [m for m in _MODIFIER_ORDER if m in mods]
    return "+".join([*ordered_mods, key_part])


def validate_shortcut(
    combo: str,
    action_id: str | None = None,
    existing: dict[str, str] | None = None,
) -> tuple[bool, str]:
    """Validate modifier requirement, supported keys, dangerous combos, and duplicates."""
    if not combo or not combo.strip():
        return False, "Shortcut cannot be empty."

    normalized = normalize_shortcut(combo)
    if not normalized:
        return (
            False,
            "Invalid shortcut. Use at least one modifier (Ctrl, Alt, Shift) plus a supported key (A-Z, 0-9, F1-F12).",
        )

    if normalized in _DANGEROUS_SHORTCUTS:
        return False, f"'{normalized}' is a reserved system shortcut and cannot be assigned."

    if existing:
        for other_id, other_combo in existing.items():
            if other_id == action_id:
                continue
            if normalize_shortcut(other_combo) == normalized:
                other_name = ACTION_LABELS.get(other_id, other_id)
                return False, f"Conflict: '{normalized}' is already assigned to '{other_name}'."

    return True, normalized


def sanitize_shortcut_map(raw: object) -> dict[str, str]:
    """Validate a loaded shortcut dictionary, falling back to defaults on invalid/duplicate entries."""
    result = dict(DEFAULT_SHORTCUTS)
    if not isinstance(raw, dict):
        return result

    used: set[str] = set()
    validated: dict[str, str] = {}

    # Migrate legacy toggle_autopilot -> toggle_auto_mcq if toggle_auto_mcq not explicitly present
    normalized_raw = dict(raw)
    if "toggle_auto_mcq" not in normalized_raw and isinstance(normalized_raw.get("toggle_autopilot"), str):
        normalized_raw["toggle_auto_mcq"] = normalized_raw["toggle_autopilot"]

    for spec in ACTION_SPECS:
        candidate = normalized_raw.get(spec.action_id, spec.default_shortcut)
        if not isinstance(candidate, str):
            candidate = spec.default_shortcut
        ok, norm = validate_shortcut(candidate)
        if ok and norm not in used:
            validated[spec.action_id] = norm
            used.add(norm)
        else:
            fallback = normalize_shortcut(spec.default_shortcut)
            if fallback not in used:
                validated[spec.action_id] = fallback
                used.add(fallback)
            else:
                # If a custom entry took this action's default, keep default for this action
                validated[spec.action_id] = fallback

    # Second pass: guarantee no two actions share a shortcut even if an earlier custom entry collided
    seen: dict[str, str] = {}
    for spec in ACTION_SPECS:
        combo = validated[spec.action_id]
        if combo in seen:
            return dict(DEFAULT_SHORTCUTS)
        seen[combo] = spec.action_id

    return validated


def shortcut_to_win32(combo: str) -> tuple[int, int] | None:
    """Convert normalized shortcut string into `(modifiers_mask, vk_code)` for `RegisterHotKey`."""
    norm = normalize_shortcut(combo)
    if not norm:
        return None
    parts = norm.split("+")
    key_name = parts[-1]
    mods = 0x4000  # MOD_NOREPEAT
    for m in parts[:-1]:
        if m == "Alt":
            mods |= 0x0001
        elif m == "Ctrl":
            mods |= 0x0002
        elif m == "Shift":
            mods |= 0x0004

    if len(key_name) == 1 and key_name.isalnum():
        vk = ord(key_name.upper())
    elif key_name in _SUPPORTED_SPECIAL_KEYS:
        vk = _SUPPORTED_SPECIAL_KEYS[key_name]
    else:
        return None
    return mods, vk


class HotkeyBackend(Protocol):
    def register(self, hotkey_id: int, combo: str) -> tuple[bool, str]: ...
    def unregister(self, hotkey_id: int) -> None: ...


class Win32HotkeyBackend:
    """Native Windows `RegisterHotKey` / `UnregisterHotKey` backend."""

    def register(self, hotkey_id: int, combo: str) -> tuple[bool, str]:
        if os.name != "nt":
            return False, "Global Win32 hotkeys are only supported on Windows."
        parsed = shortcut_to_win32(combo)
        if parsed is None:
            return False, f"Unsupported shortcut '{combo}'."
        mods, vk = parsed
        ok = ctypes.windll.user32.RegisterHotKey(None, hotkey_id, mods, vk)
        if not ok:
            err_code = ctypes.windll.kernel32.GetLastError()
            if err_code == 1409:
                return False, f"Windows rejected shortcut '{combo}' (error 1409: already registered by another app)."
            return False, f"Windows rejected shortcut '{combo}' (error {err_code}; may be in use by another app)."
        return True, ""

    def unregister(self, hotkey_id: int) -> None:
        if os.name == "nt":
            try:
                ctypes.windll.user32.UnregisterHotKey(None, hotkey_id)
            except Exception:
                pass


class Win32NativeEventFilter(QAbstractNativeEventFilter):
    """Receives `WM_HOTKEY` (0x0312) on the Qt main thread and dispatches safely."""

    WM_HOTKEY = 0x0312

    def __init__(self, on_hotkey_id: Callable[[int], None]) -> None:
        super().__init__()
        self._on_hotkey_id = on_hotkey_id

    def nativeEventFilter(self, eventType: bytes, message: int):  # noqa: N802
        if os.name == "nt" and eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                from ctypes import wintypes
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == self.WM_HOTKEY:
                    self._on_hotkey_id(int(msg.wParam))
                    return True, 0
            except Exception:
                pass
        return False, 0


class GlobalShortcutManager(QObject):
    """Manages global shortcut registration, immediate updates, and clean exit teardown."""

    shortcut_triggered = Signal(str)  # action_id
    registration_error = Signal(str)

    def __init__(self, backend: HotkeyBackend | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._backend: HotkeyBackend = backend or Win32HotkeyBackend()
        self._enabled: bool = True
        self._shortcuts: dict[str, str] = dict(DEFAULT_SHORTCUTS)
        self._registered_ids: dict[str, int] = {}
        self._id_to_action: dict[int, str] = {}
        self._conflicts: dict[str, str] = {}
        self._alternatives: dict[str, str] = {}
        self._next_id: int = 100

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def shortcuts(self) -> dict[str, str]:
        return dict(self._shortcuts)

    @property
    def conflicts(self) -> dict[str, str]:
        return dict(self._conflicts)

    @property
    def alternatives(self) -> dict[str, str]:
        return dict(self._alternatives)

    def is_globally_registered(self, action_id: str) -> bool:
        return action_id in self._registered_ids

    def find_safe_alternative(self, action_id: str) -> str:
        """Return a valid, unconflicting alternative shortcut by probing the backend safely."""
        used = set(self._shortcuts.values())
        candidates = list(SAFE_FALLBACK_CANDIDATES.get(action_id, ())) + list(_GENERAL_FALLBACK_POOL)
        for cand in candidates:
            ok, norm = validate_shortcut(cand, action_id=action_id, existing=self._shortcuts)
            if not ok or norm in used:
                continue
            probe_id = self._next_id
            self._next_id += 1
            reg_ok, _ = self._backend.register(probe_id, norm)
            if reg_ok:
                self._backend.unregister(probe_id)
                return norm
        return ""

    def apply_shortcuts(self, shortcuts: dict[str, str], enabled: bool) -> list[str]:
        """Unregister previous shortcuts and register the new validated mapping."""
        self.unregister_all()
        self._shortcuts = sanitize_shortcut_map(shortcuts)
        self._enabled = bool(enabled)
        self._conflicts.clear()
        self._alternatives.clear()

        if not self._enabled:
            return []

        errors: list[str] = []
        seen_combos: set[str] = set()
        for spec in ACTION_SPECS:
            combo = self._shortcuts[spec.action_id]
            if combo in seen_combos:
                err = f"Duplicate shortcut '{combo}' skipped for '{spec.label}'."
                self._conflicts[spec.action_id] = err
                errors.append(err)
                self.registration_error.emit(err)
                continue
            seen_combos.add(combo)

            hk_id = self._next_id
            self._next_id += 1
            ok, err = self._backend.register(hk_id, combo)
            if ok:
                self._registered_ids[spec.action_id] = hk_id
                self._id_to_action[hk_id] = spec.action_id
            else:
                alt = self.find_safe_alternative(spec.action_id)
                if alt:
                    self._alternatives[spec.action_id] = alt
                    full_err = f"{err} Suggested alternative: {alt}."
                else:
                    full_err = err
                self._conflicts[spec.action_id] = full_err
                errors.append(full_err)
                self.registration_error.emit(full_err)
        return errors

    def update_single_shortcut(self, action_id: str, new_combo: str) -> tuple[bool, str]:
        """Validate, unregister old shortcut, and register replacement immediately."""
        ok, result = validate_shortcut(new_combo, action_id=action_id, existing=self._shortcuts)
        if not ok:
            return False, result

        prev_combo = self._shortcuts.get(action_id, DEFAULT_SHORTCUTS[action_id])

        # Unregister old registration first
        old_id = self._registered_ids.pop(action_id, None)
        if old_id is not None:
            self._id_to_action.pop(old_id, None)
            self._backend.unregister(old_id)

        if not self._enabled:
            self._shortcuts[action_id] = result
            self._conflicts.pop(action_id, None)
            self._alternatives.pop(action_id, None)
            return True, result

        hk_id = self._next_id
        self._next_id += 1
        reg_ok, reg_err = self._backend.register(hk_id, result)
        if not reg_ok:
            alt = self.find_safe_alternative(action_id)
            if alt:
                self._alternatives[action_id] = alt
            self._conflicts[action_id] = reg_err
            # Attempt to restore previous registration so user is not left without a shortcut
            restore_id = self._next_id
            self._next_id += 1
            restored, _ = self._backend.register(restore_id, prev_combo)
            if restored:
                self._registered_ids[action_id] = restore_id
                self._id_to_action[restore_id] = action_id
            self.registration_error.emit(reg_err)
            return False, reg_err

        self._shortcuts[action_id] = result
        self._conflicts.pop(action_id, None)
        self._alternatives.pop(action_id, None)
        self._registered_ids[action_id] = hk_id
        self._id_to_action[hk_id] = action_id
        return True, result

    def set_enabled(self, enabled: bool) -> list[str]:
        return self.apply_shortcuts(self._shortcuts, enabled=enabled)

    def dispatch_hotkey_id(self, hotkey_id: int) -> bool:
        action_id = self._id_to_action.get(hotkey_id)
        if action_id:
            self.shortcut_triggered.emit(action_id)
            return True
        return False

    def unregister_all(self) -> None:
        for hk_id in list(self._registered_ids.values()):
            self._backend.unregister(hk_id)
        self._registered_ids.clear()
        self._id_to_action.clear()
        self._registered_ids.clear()
        self._id_to_action.clear()
