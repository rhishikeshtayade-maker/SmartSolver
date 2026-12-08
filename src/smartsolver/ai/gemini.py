"""Configurable Gemini REST client reconstructed from `bot.pyc` (`L128-228`).

Reconstructed functions:
- `lock_best_working_model` (`bot.py:128`) -> `GeminiClient.lock_best_working_model()`
- `call_ai` (`bot.py:168`) -> `GeminiClient.call_ai()`

Adapted with an injectable `transport` (`urllib.request.urlopen` signature) so tests
run offline with mocked responses, HTTP errors, and timeouts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import time
from typing import Any, Callable, Protocol
import urllib.error
import urllib.request


PREFERRED_MODELS: tuple[str, ...] = (
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-2.0-flash-001",
    "gemini-flash-latest",
    "gemini-2.5-pro",
)
FALLBACK_MODELS: list[str] = ["gemini-2.5-flash", "gemini-2.0-flash"]
DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


class HTTPResponseLike(Protocol):
    def read(self) -> bytes: ...
    def __enter__(self) -> "HTTPResponseLike": ...
    def __exit__(self, *args: object) -> None: ...


TransportFn = Callable[[urllib.request.Request, float], HTTPResponseLike]


def _default_urlopen(req: urllib.request.Request, timeout: float) -> HTTPResponseLike:
    return urllib.request.urlopen(req, timeout=timeout)


@dataclass
class GeminiConfig:
    """Runtime configuration for GeminiClient (no hardcoded API key)."""

    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    model_discovery_timeout_s: float = 10.0
    default_generate_timeout_s: float = 25.0
    retry_sleep_s: float = 0.3


@dataclass
class ModelLimits:
    input_token_limit: int | None = None
    output_token_limit: int | None = None


@dataclass
class ModelLockResult:
    ok: bool
    models: list[str] = field(default_factory=list)
    active_model: str = "gemini-2.5-flash"
    model_limits: dict[str, ModelLimits] = field(default_factory=dict)
    invalid_key: bool = False
    error: str = ""


@dataclass
class GeminiResponse:
    text: str | None
    model: str
    invalid_key: bool = False
    error: str = ""
    finish_reason: str = ""
    truncated: bool = False


class GeminiClient:
    """Configurable Gemini REST client preserving `bot.pyc` model ranking & retry logic."""

    def __init__(
        self,
        config: GeminiConfig | None = None,
        transport: TransportFn | None = None,
    ) -> None:
        self.config = config or GeminiConfig()
        self._transport: TransportFn = transport or _default_urlopen
        self.best_working_models: list[str] = []
        self.current_model_idx: int = 0
        self.active_model: str = "gemini-2.5-flash"
        self.model_limits: dict[str, ModelLimits] = {}

    def get_model_limits(self, model_name: str | None = None) -> ModelLimits:
        name = model_name or self.active_model
        return self.model_limits.get(name, ModelLimits())

    @staticmethod
    def estimate_token_count(text: str) -> int:
        if not text:
            return 0
        # Conservative estimate (~3 chars/token for mixed prose and dense code)
        return max(1, (len(text) + 2) // 3)

    def check_context_fit(
        self,
        prompt: str,
        model_name: str | None = None,
        reserved_output_tokens: int = 2048,
    ) -> tuple[bool, int, int | None]:
        est_tokens = self.estimate_token_count(prompt)
        limits = self.get_model_limits(model_name)
        if limits.input_token_limit is None:
            return True, est_tokens, None
        fits = (est_tokens + max(0, reserved_output_tokens)) <= limits.input_token_limit
        return fits, est_tokens, limits.input_token_limit

    def set_api_key(self, api_key: str) -> None:
        self.config.api_key = api_key.strip()

    def lock_best_working_model(self) -> ModelLockResult:
        """Reconstructed `bot.py:128` — discovers and ranks available Gemini models."""
        if not self.config.api_key:
            self.best_working_models = list(FALLBACK_MODELS)
            self.current_model_idx = 0
            self.active_model = self.best_working_models[0]
            return ModelLockResult(
                ok=False,
                models=list(self.best_working_models),
                active_model=self.active_model,
                invalid_key=True,
                error="API key is empty.",
            )

        url = f"{self.config.base_url.rstrip('/')}/models?key={self.config.api_key}"
        req = urllib.request.Request(url, headers={"Content-Type": "application/json"})

        try:
            with self._transport(req, self.config.model_discovery_timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))

            available: list[str] = []
            discovered_limits: dict[str, ModelLimits] = {}
            for m in data.get("models", []):
                methods = m.get("supportedGenerationMethods", [])
                name = str(m.get("name", "")).replace("models/", "")
                if "generateContent" in methods and "gemini" in name:
                    available.append(name)
                    in_lim = m.get("inputTokenLimit")
                    out_lim = m.get("outputTokenLimit")
                    discovered_limits[name] = ModelLimits(
                        input_token_limit=int(in_lim) if isinstance(in_lim, (int, float)) else None,
                        output_token_limit=int(out_lim) if isinstance(out_lim, (int, float)) else None,
                    )

            ranked = [p for p in PREFERRED_MODELS if p in available]
            for a in available:
                if (
                    a not in ranked
                    and "vision" not in a
                    and "embedding" not in a
                    and "tts" not in a
                ):
                    ranked.append(a)

            if ranked:
                self.best_working_models = ranked
                self.current_model_idx = 0
                self.active_model = ranked[0]
                self.model_limits = discovered_limits
                return ModelLockResult(
                    ok=True,
                    models=list(ranked),
                    active_model=self.active_model,
                    model_limits=dict(discovered_limits),
                )

        except urllib.error.HTTPError as e:
            try:
                err_body = e.read().decode("utf-8", errors="ignore")
            except Exception:
                err_body = ""
            if e.code in (400, 403) and "API_KEY_INVALID" in err_body:
                return ModelLockResult(
                    ok=False,
                    models=[],
                    active_model=self.active_model,
                    invalid_key=True,
                    error=f"HTTP {e.code}: API_KEY_INVALID",
                )
            error_msg = f"HTTP {e.code}"
        except Exception as exc:
            error_msg = str(exc)
        else:
            error_msg = "No matching Gemini models returned; using defaults."

        self.best_working_models = list(FALLBACK_MODELS)
        self.current_model_idx = 0
        self.active_model = self.best_working_models[0]
        return ModelLockResult(
            ok=True,
            models=list(self.best_working_models),
            active_model=self.active_model,
            error=error_msg,
        )

    def call_ai(
        self,
        prompt: str,
        images_b64: str | list[str] | None = None,
        mime_type: str = "image/jpeg",
        max_timeout: float | None = None,
        thinking_budget: int | None = 0,
        max_output_tokens: int | None = None,
        response_mime_type: str | None = None,
    ) -> GeminiResponse:
        """Reconstructed `bot.py:168` — calls `:generateContent` with model rotation."""
        timeout_s = max_timeout if max_timeout is not None else self.config.default_generate_timeout_s

        if not self.best_working_models:
            lock_res = self.lock_best_working_model()
            if lock_res.invalid_key and not self.config.api_key:
                return GeminiResponse(
                    text=None,
                    model=self.active_model,
                    invalid_key=True,
                    error=lock_res.error,
                )

        parts: list[dict[str, Any]] = [{"text": prompt}]
        if images_b64:
            img_list = [images_b64] if isinstance(images_b64, str) else images_b64
            for img in img_list:
                if img:
                    parts.append({"inline_data": {"mime_type": mime_type, "data": img}})

        last_error = ""
        for _ in range(len(self.best_working_models)):
            model_name = self.best_working_models[self.current_model_idx]
            self.active_model = model_name
            url = (
                f"{self.config.base_url.rstrip('/')}/models/"
                f"{model_name}:generateContent?key={self.config.api_key}"
            )
            payload: dict[str, Any] = {
                "contents": [{"parts": parts}],
                "generationConfig": {
                    "temperature": 0.0,
                    "topP": 1.0,
                    "topK": 1,
                },
            }
            limits = self.get_model_limits(model_name)
            if max_output_tokens is not None and max_output_tokens > 0:
                eff_max_out = (
                    min(int(max_output_tokens), limits.output_token_limit)
                    if limits.output_token_limit is not None
                    else int(max_output_tokens)
                )
                payload["generationConfig"]["maxOutputTokens"] = eff_max_out
            if response_mime_type:
                payload["generationConfig"]["responseMimeType"] = response_mime_type
            if "2.5-flash" in model_name and thinking_budget is not None:
                payload["generationConfig"]["thinkingConfig"] = {
                    "thinkingBudget": int(thinking_budget)
                }

            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )

            try:
                with self._transport(req, timeout_s) as resp:
                    result = json.loads(resp.read().decode("utf-8"))
                text = self._extract_text(result)
                finish_reason = self._extract_finish_reason(result)
                is_trunc = finish_reason == "MAX_TOKENS"
                if text:
                    return GeminiResponse(
                        text=text,
                        model=model_name,
                        finish_reason=finish_reason,
                        truncated=is_trunc,
                    )
                last_error = f"Empty candidates from {model_name}"
            except urllib.error.HTTPError as e:
                try:
                    err_body = e.read().decode("utf-8", errors="ignore")
                except Exception:
                    err_body = ""

                if e.code == 400 and (
                    "thinkingConfig" in err_body
                    or "maxOutputTokens" in err_body
                    or "responseMimeType" in err_body
                ):
                    try:
                        if "thinkingConfig" in err_body:
                            payload["generationConfig"].pop("thinkingConfig", None)
                        if "maxOutputTokens" in err_body:
                            payload["generationConfig"].pop("maxOutputTokens", None)
                        if "responseMimeType" in err_body:
                            payload["generationConfig"].pop("responseMimeType", None)
                        req2 = urllib.request.Request(
                            url,
                            data=json.dumps(payload).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                        )
                        with self._transport(req2, timeout_s) as resp2:
                            result2 = json.loads(resp2.read().decode("utf-8"))
                        text2 = self._extract_text_genexpr(result2)
                        finish_reason2 = self._extract_finish_reason(result2)
                        if text2:
                            return GeminiResponse(
                                text=text2,
                                model=model_name,
                                finish_reason=finish_reason2,
                                truncated=(finish_reason2 == "MAX_TOKENS"),
                            )
                    except Exception as retry_exc:
                        last_error = str(retry_exc)
                        self._rotate_model()
                elif e.code in (429, 503, 404):
                    last_error = f"HTTP {e.code} on {model_name}"
                    self._rotate_model()
                    if self.config.retry_sleep_s > 0:
                        time.sleep(self.config.retry_sleep_s)
                elif e.code == 401 or (
                    e.code in (400, 403)
                    and (
                        "API_KEY_INVALID" in err_body
                        or "API key not valid" in err_body
                        or "PERMISSION_DENIED" in err_body
                    )
                ):
                    return GeminiResponse(
                        text=None,
                        model=model_name,
                        invalid_key=True,
                        error=f"HTTP {e.code}: Authentication failed (check Gemini API key).",
                    )
                else:
                    last_error = f"HTTP {e.code} on {model_name}"
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                self._rotate_model()

        return GeminiResponse(text=None, model=self.active_model, error=last_error)

    def _rotate_model(self) -> None:
        if self.best_working_models:
            self.current_model_idx = (self.current_model_idx + 1) % len(self.best_working_models)
            self.active_model = self.best_working_models[self.current_model_idx]

    @staticmethod
    def _extract_finish_reason(result: dict[str, Any]) -> str:
        candidates = result.get("candidates", [])
        if not candidates or not isinstance(candidates, list):
            return ""
        return str(candidates[0].get("finishReason", "") or "")

    @staticmethod
    def _extract_text(result: dict[str, Any]) -> str:
        candidates = result.get("candidates", [])
        if not candidates:
            return ""
        content_parts = candidates[0].get("content", {}).get("parts", [])
        text_out = ""
        for p in content_parts:
            if "text" in p and not p.get("thought", False):
                text_out += p["text"]
        return text_out.strip()

    @staticmethod
    def _extract_text_genexpr(result: dict[str, Any]) -> str:
        cands = result.get("candidates", [])
        if not cands:
            return ""
        parts = cands[0].get("content", {}).get("parts", [])
        return "".join(
            p.get("text", "") for p in parts if not p.get("thought", False)
        ).strip()
