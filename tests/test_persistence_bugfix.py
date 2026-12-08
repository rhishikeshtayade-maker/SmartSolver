"""Tests for DPAPI API-key persistence, restart restoration, field isolation, and error handling."""

from __future__ import annotations

import base64
import json
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
import pytest

from smartsolver.app import build_main_window
from smartsolver.config import (
    ENV_GEMINI_API_KEY,
    LocalConfig,
    SecureStorageError,
    load_local_config,
    save_local_config,
    update_config_fields,
)
from smartsolver.shortcuts import DEFAULT_SHORTCUTS, GlobalShortcutManager
from smartsolver.state import CommandType, ConnectionState
from smartsolver.ui.main_window import MainWindow
from smartsolver.worker import BotWorkerThread


class _MockProtector:
    """Deterministic reversible mock protector for unit tests."""

    def encrypt(self, plaintext: str) -> str:
        return "MOCK_DPAPI:" + base64.b64encode(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, token: str) -> str:
        if not token.startswith("MOCK_DPAPI:"):
            raise SecureStorageError("Corrupted mock token")
        return base64.b64decode(token.split(":", 1)[1].encode("ascii")).decode("utf-8")


class _FailingProtector:
    """Simulates missing or unavailable Windows DPAPI support."""

    def encrypt(self, plaintext: str) -> str:
        raise SecureStorageError("Windows DPAPI is unavailable.")

    def decrypt(self, token: str) -> str:
        raise SecureStorageError("Windows DPAPI is unavailable.")


class _FakeHotkeyBackend:
    def register(self, hotkey_id: int, combo: str) -> tuple[bool, str]:
        return True, ""

    def unregister(self, hotkey_id: int) -> None:
        return None


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _pump(app: QApplication, sec: float = 0.15) -> None:
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def test_save_and_reload_api_key_never_plaintext(tmp_path, monkeypatch):
    monkeypatch.delenv(ENV_GEMINI_API_KEY, raising=False)
    cfg_path = tmp_path / "user_config.json"
    origin_path = tmp_path / ".bot_origin_id"
    prot = _MockProtector()

    secret = "AIzaSyEncryptedKeyCheck123456"
    save_local_config(
        LocalConfig(user_name="Suraj", api_key=secret, machine_id="M1"),
        config_file=cfg_path,
        protector=prot,
    )

    raw_text = cfg_path.read_text(encoding="utf-8")
    assert secret not in raw_text
    raw_json = json.loads(raw_text)
    assert "api_key" not in raw_json
    assert raw_json["api_key_dpapi"].startswith("MOCK_DPAPI:")

    loaded = load_local_config(config_file=cfg_path, origin_file=origin_path, protector=prot)
    assert loaded.api_key == secret
    assert loaded.api_key_source == "dpapi"


def test_custom_shortcuts_and_api_key_preserve_each_other(tmp_path, monkeypatch):
    monkeypatch.delenv(ENV_GEMINI_API_KEY, raising=False)
    cfg_path = tmp_path / "user_config.json"
    origin_path = tmp_path / ".bot_origin_id"
    prot = _MockProtector()

    # 1. Save API key
    update_config_fields(cfg_path, protector=prot, api_key="AIzaSyKeepMeSafe999", user_name="Suraj")
    # 2. Update custom shortcuts
    custom_sc = dict(DEFAULT_SHORTCUTS)
    custom_sc["solve_current"] = "Ctrl+Alt+S"
    update_config_fields(cfg_path, protector=prot, shortcuts=custom_sc, global_shortcuts_enabled=False)

    loaded1 = load_local_config(config_file=cfg_path, origin_file=origin_path, protector=prot)
    assert loaded1.api_key == "AIzaSyKeepMeSafe999"
    assert loaded1.shortcuts["solve_current"] == "Ctrl+Alt+S"
    assert loaded1.global_shortcuts_enabled is False

    # 3. Update API key again -> shortcuts must remain intact
    update_config_fields(cfg_path, protector=prot, api_key="AIzaSyUpdatedKey777")
    loaded2 = load_local_config(config_file=cfg_path, origin_file=origin_path, protector=prot)
    assert loaded2.api_key == "AIzaSyUpdatedKey777"
    assert loaded2.shortcuts["solve_current"] == "Ctrl+Alt+S"
    assert loaded2.global_shortcuts_enabled is False
    assert loaded2.user_name == "Suraj"


def test_corrupted_config_handled_gracefully(tmp_path, monkeypatch):
    monkeypatch.delenv(ENV_GEMINI_API_KEY, raising=False)
    cfg_path = tmp_path / "user_config.json"
    origin_path = tmp_path / ".bot_origin_id"
    cfg_path.write_text("{corrupt json!!!", encoding="utf-8")

    loaded = load_local_config(config_file=cfg_path, origin_file=origin_path, protector=_MockProtector())
    assert loaded.api_key == ""
    assert loaded.has_api_key is False
    assert loaded.shortcuts == DEFAULT_SHORTCUTS


def test_restart_simulation_restores_key_into_gemini_client(qapp, tmp_path, monkeypatch):
    monkeypatch.delenv(ENV_GEMINI_API_KEY, raising=False)
    cfg_path = tmp_path / "user_config.json"
    prot = _MockProtector()

    # Session 1: user enters API key in Settings -> worker saves it encrypted
    worker1 = BotWorkerThread(poll_interval_s=0.01, use_mock_browser=True, config_file=cfg_path, secret_protector=prot)
    win1 = MainWindow(
        worker=worker1,
        shortcut_manager=GlobalShortcutManager(backend=_FakeHotkeyBackend()),
        config_file=cfg_path,
        install_native_filter=False,
        secret_protector=prot,
    )
    _pump(qapp, 0.1)
    win1._settings._input_api_key.setText("AIzaSyRestartPersistKey123")
    win1._settings._btn_save_key.click()
    _pump(qapp, 0.15)
    assert "Configured" in win1._settings._lbl_key_status.text()
    assert "AIzaSyRestartPersistKey123" not in win1._logs_full.visible_text()
    win1.close()

    # Session 2: restart loads encrypted key into worker + GeminiClient
    reloaded = load_local_config(config_file=cfg_path, protector=prot)
    assert reloaded.api_key == "AIzaSyRestartPersistKey123"
    worker2 = BotWorkerThread(poll_interval_s=0.01, use_mock_browser=True, config_file=cfg_path, secret_protector=prot)
    worker2._gemini.set_api_key(reloaded.api_key)
    win2 = MainWindow(
        worker=worker2,
        shortcut_manager=GlobalShortcutManager(backend=_FakeHotkeyBackend()),
        config_file=cfg_path,
        install_native_filter=False,
        secret_protector=prot,
    )
    _pump(qapp, 0.1)
    assert worker2._gemini.config.api_key == "AIzaSyRestartPersistKey123"
    win2.close()


def test_mock_and_live_startup_use_same_config_source(qapp, tmp_path, monkeypatch):
    monkeypatch.delenv(ENV_GEMINI_API_KEY, raising=False)
    cfg_path = tmp_path / "user_config.json"

    # Use real DPAPI on Windows (or skip if non-Windows)
    if os.name == "nt":
        save_local_config(
            LocalConfig(user_name="Suraj", api_key="AIzaSyUnifiedStartupKey888", machine_id="M1"),
            config_file=cfg_path,
        )
        win_mock = build_main_window(live=False, config_file=cfg_path)
        win_live = build_main_window(live=True, config_file=cfg_path)
        _pump(qapp, 0.1)

        assert win_mock._worker._gemini.config.api_key == "AIzaSyUnifiedStartupKey888"
        assert win_live._worker._gemini.config.api_key == "AIzaSyUnifiedStartupKey888"
        assert win_mock._worker.current_state.gemini_state == ConnectionState.CONNECTED
        assert win_live._worker.current_state.gemini_state == ConnectionState.CONNECTED
        assert win_mock._worker.current_state.has_api_key is True
        assert win_live._worker.current_state.has_api_key is True

        win_mock.close()
        win_live.close()


def test_missing_dpapi_raises_clear_error_no_plaintext_fallback(qapp, tmp_path):
    cfg_path = tmp_path / "user_config.json"
    failing = _FailingProtector()

    with pytest.raises(SecureStorageError, match="unavailable"):
        update_config_fields(cfg_path, protector=failing, api_key="AIzaSyMustNotBePlaintext")

    assert not cfg_path.exists()

    worker = BotWorkerThread(
        poll_interval_s=0.01,
        use_mock_browser=True,
        config_file=cfg_path,
        secret_protector=failing,
    )
    logs = []
    worker.log_emitted.connect(logs.append)
    worker.start()
    worker.enqueue(CommandType.UPDATE_API_KEY, api_key="AIzaSyMustNotBePlaintext")
    _pump(qapp, 0.15)
    worker.request_shutdown()
    assert worker.wait(2000)

    assert not cfg_path.exists()
    assert any(e.level == "ERROR" and "unavailable" in e.message.lower() for e in logs)
    assert all("AIzaSyMustNotBePlaintext" not in e.message for e in logs)
