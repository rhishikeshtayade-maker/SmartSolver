"""Unit tests for AppState and secret redaction in logs."""

from smartsolver.state import (
    AppState,
    ConnectionState,
    SolverMode,
    TypingMode,
    make_log_entry,
    sanitize_log_message,
)


def test_sanitize_log_message_redacts_api_keys_and_tokens():
    raw_key = "AIzaSyDummyTestKey1234567890"
    msg = f"Calling https://example.test/v1beta/models?key={raw_key} with Bearer secret.tok.123"
    cleaned = sanitize_log_message(msg)

    assert raw_key not in cleaned
    assert "secret.tok.123" not in cleaned
    assert "[REDACTED_API_KEY]" in cleaned or "[REDACTED]" in cleaned


def test_make_log_entry_uppercases_level_and_redacts():
    entry = make_log_entry("warning", "Gemini", "Rejected key AIzaSyAbcDef1234567890")
    assert entry.level == "WARNING"
    assert entry.source == "Gemini"
    assert "AIzaSyAbcDef1234567890" not in entry.message
    assert "[REDACTED_API_KEY]" in entry.message


def test_app_state_clone_is_immutable():
    s1 = AppState()
    s2 = s1.clone_with(
        browser_state=ConnectionState.CONNECTED,
        solver_mode=SolverMode.AUTOPILOT,
        typing_mode=TypingMode.LIVE,
        solved_count=5,
    )
    assert s1.browser_state == ConnectionState.DISCONNECTED
    assert s1.solved_count == 0
    assert s2.browser_state == ConnectionState.CONNECTED
    assert s2.solver_mode == SolverMode.AUTOPILOT
    assert s2.typing_mode == TypingMode.LIVE
    assert s2.solved_count == 5
