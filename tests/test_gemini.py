"""Unit tests for configurable GeminiClient using mocked HTTP transports (no network)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

from smartsolver.ai.gemini import GeminiClient, GeminiConfig


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


def _http_error(code: int, body: dict | str) -> urllib.error.HTTPError:
    raw = json.dumps(body).encode("utf-8") if isinstance(body, dict) else body.encode("utf-8")
    return urllib.error.HTTPError(
        url="https://mock.gemini.local",
        code=code,
        msg="Error",
        hdrs=None,
        fp=io.BytesIO(raw),
    )


def test_lock_best_working_model_ranks_preferred_and_excludes_vision_tts():
    models_payload = {
        "models": [
            {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-1.5-vision", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-2.0-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-2.5-flash-tts", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
        ]
    }

    def transport(req: urllib.request.Request, timeout: float):
        assert "/models?key=MOCK_KEY" in req.full_url
        return _FakeResponse(models_payload)

    client = GeminiClient(GeminiConfig(api_key="MOCK_KEY", retry_sleep_s=0.0), transport=transport)
    res = client.lock_best_working_model()

    assert res.ok is True
    assert res.active_model == "gemini-2.5-flash"
    assert res.models == ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-2.5-pro"]


def test_lock_best_working_model_handles_invalid_api_key():
    def transport(req: urllib.request.Request, timeout: float):
        raise _http_error(400, {"error": {"status": "INVALID_ARGUMENT", "message": "API_KEY_INVALID"}})

    client = GeminiClient(GeminiConfig(api_key="BAD_KEY", retry_sleep_s=0.0), transport=transport)
    res = client.lock_best_working_model()

    assert res.ok is False
    assert res.invalid_key is True
    assert "API_KEY_INVALID" in res.error


def test_call_ai_strips_thinking_config_on_400_and_rotates_on_429():
    calls: list[tuple[str, dict]] = []

    def transport(req: urllib.request.Request, timeout: float):
        body = json.loads(req.data.decode("utf-8")) if req.data else {}
        calls.append((req.full_url, body))

        # 1st call: 2.5-flash returns 400 complaining about thinkingConfig
        if len(calls) == 1:
            raise _http_error(400, "Unknown field thinkingConfig")
        # 2nd call (retry without thinkingConfig): returns 429 rate limit
        if len(calls) == 2:
            raise _http_error(429, "Quota exceeded")
        # 3rd call (rotated to gemini-2.0-flash): succeeds, ignoring thought parts
        return _FakeResponse(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "internal thought", "thought": True},
                                {"text": '{"selected_option_ids": [1]}'},
                            ]
                        }
                    }
                ]
            }
        )

    client = GeminiClient(GeminiConfig(api_key="MOCK_KEY", retry_sleep_s=0.0), transport=transport)
    client.best_working_models = ["gemini-2.5-flash", "gemini-2.0-flash"]

    resp = client.call_ai("Solve", images_b64="AAAA", thinking_budget=0)
    assert resp.text == '{"selected_option_ids": [1]}'
    assert resp.model == "gemini-2.0-flash"
    assert resp.invalid_key is False
    assert "thinkingConfig" in calls[0][1]["generationConfig"]
    assert "thinkingConfig" not in calls[1][1]["generationConfig"]


def test_call_ai_handles_timeouts_gracefully():
    def transport(req: urllib.request.Request, timeout: float):
        raise TimeoutError("Read timed out")

    client = GeminiClient(GeminiConfig(api_key="MOCK_KEY", retry_sleep_s=0.0), transport=transport)
    client.best_working_models = ["gemini-2.5-flash", "gemini-2.0-flash"]

    resp = client.call_ai("Solve", max_timeout=5.0)
    assert resp.text is None
    assert resp.invalid_key is False
    assert "TimeoutError" in resp.error
