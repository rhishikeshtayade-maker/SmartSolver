"""Unit tests for reconstructed local configuration and origin tagging."""

from __future__ import annotations

import json

from smartsolver.config import (
    ENV_GEMINI_API_KEY,
    LocalConfig,
    check_and_tag_origin,
    get_machine_id,
    load_local_config,
    save_local_config,
)


def test_get_machine_id_format():
    mid = get_machine_id()
    assert isinstance(mid, str)
    assert len(mid) == 12
    assert mid == mid.upper()


def test_save_and_load_local_config_with_env_override(tmp_path, monkeypatch):
    monkeypatch.delenv(ENV_GEMINI_API_KEY, raising=False)
    cfg_path = tmp_path / "user_config.json"
    origin_path = tmp_path / ".bot_origin_id"

    cfg = LocalConfig(
        user_name="Suraj",
        api_key="AIzaSyFileKey1234567890",
        machine_id="ABC123DEF456",
        solved_count=7,
    )
    assert save_local_config(cfg, config_file=cfg_path) is True

    loaded = load_local_config(config_file=cfg_path, origin_file=origin_path)
    assert loaded.user_name == "Suraj"
    assert loaded.api_key == "AIzaSyFileKey1234567890"
    assert loaded.api_key_source == "dpapi"
    assert loaded.solved_count == 7
    assert loaded.shared_from == "Original Owner"

    # Environment variable takes precedence when prefer_env_key=True
    monkeypatch.setenv(ENV_GEMINI_API_KEY, "AIzaSyEnvOverride98765")
    loaded_env = load_local_config(config_file=cfg_path, origin_file=origin_path)
    assert loaded_env.api_key == "AIzaSyEnvOverride98765"
    assert loaded_env.api_key_source == "env"


def test_check_and_tag_origin_detects_shared_copy(tmp_path):
    origin_path = tmp_path / ".bot_origin_id"
    origin_path.write_text(
        json.dumps({"machine_id": "ORIG00000001", "user_name": "Alice"}),
        encoding="utf-8",
    )
    status = check_and_tag_origin("OTHER0000002", "Bob", origin_file=origin_path)
    assert status == "Shared by Alice (ORIG00000001)"
