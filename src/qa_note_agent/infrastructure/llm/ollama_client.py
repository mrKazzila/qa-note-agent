from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from ipaddress import ip_address
from time import perf_counter
from types import TracebackType
from typing import Any
from urllib.parse import urlsplit

import structlog

from qa_note_agent.application.dtos.llm import (
    LlmGenerateRequest,
    LlmGenerateResponse,
)
from qa_note_agent.application.ports.llm import LlmClient
from qa_note_agent.application.ports.tracing import NullTracer, Tracer
from qa_note_agent.infrastructure.llm.errors import (
    LlmModelNotFoundError,
    OllamaClientError,
)

logger = structlog.get_logger(__name__)
_MAX_HTTP_RESPONSE_BYTES = 1_000_000


@dataclass(frozen=True, slots=True)
class OllamaLlmClient(LlmClient):
    """LLM client implementation based on local Ollama API."""

    base_url: str = "http://localhost:11434"
    model: str = "qwen2.5"
    timeout_seconds: float = 120.0
    default_options: dict[str, object] | None = None
    tracer: Tracer = NullTracer()

    def generate(self, request: LlmGenerateRequest) -> LlmGenerateResponse:
        payload: dict[str, object] = {
            "model": self.model,
            "prompt": request.prompt,
            "stream": False,
        }

        if request.system_prompt is not None:
            payload["system"] = request.system_prompt

        options = self._merge_options(request.options)

        if options:
            payload["options"] = options
        if request.format is not None:
            payload["format"] = request.format

        response_text: str | None = None
        caught_error: Exception | None = None
        error_traceback: TracebackType | None = None

        with self.tracer.start_generation(
            name="ollama.generate",
            model="ollama",
            metadata={
                "provider": "ollama",
                "path": "/api/generate",
            },
            model_parameters=_coerce_model_parameters(options),
        ) as generation:
            try:
                response_data = self._post_json(
                    path="/api/generate",
                    payload=payload,
                )

                raw_response_text = response_data.get("response")

                if not isinstance(raw_response_text, str):
                    msg = (
                        "Ollama response does not contain string "
                        "`response` field."
                    )
                    raise OllamaClientError(msg)

                response_text = raw_response_text.strip()
                generation.update(
                    usage_details=_extract_usage_details(response_data),
                    metadata={
                        "provider": "ollama",
                        "path": "/api/generate",
                        "eval_count": response_data.get("eval_count"),
                        "prompt_eval_count": response_data.get(
                            "prompt_eval_count",
                        ),
                        "total_duration": response_data.get("total_duration"),
                    },
                )
            except Exception as error:
                generation.update(
                    metadata={
                        "provider": "ollama",
                        "path": "/api/generate",
                        "error_code": _generation_error_code(error),
                    },
                )
                caught_error = error
                error_traceback = error.__traceback__

        if caught_error is not None:
            raise caught_error.with_traceback(error_traceback) from None

        assert response_text is not None

        return LlmGenerateResponse(text=response_text)

    def _merge_options(
        self,
        request_options: dict[str, object] | None,
    ) -> dict[str, object]:
        options: dict[str, object] = {}

        if self.default_options is not None:
            options.update(self.default_options)

        if request_options is not None:
            options.update(request_options)

        return options

    def _post_json(
        self,
        *,
        path: str,
        payload: dict[str, object],
    ) -> dict[str, object]:
        started_at = perf_counter()
        url = self.base_url.rstrip("/") + path
        body = json.dumps(payload).encode("utf-8")

        http_request = urllib.request.Request(
            url=url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        raw_body_bytes: bytes | None = None
        http_error_status: int | None = None
        http_error_code: str | None = None
        try:
            with urllib.request.urlopen(
                http_request,
                timeout=self.timeout_seconds,
            ) as response:
                raw_body_bytes = response.read(_MAX_HTTP_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            error_body_bytes = error.read(_MAX_HTTP_RESPONSE_BYTES + 1)
            http_error_status = error.code
            if len(error_body_bytes) > _MAX_HTTP_RESPONSE_BYTES:
                http_error_code = "error_response_too_large"
            elif error.code == 404:
                error_body = error_body_bytes.decode(
                    "utf-8",
                    errors="replace",
                )
                error_message = _extract_ollama_error_message(error_body)
                if _extract_missing_model(error_message) is not None:
                    http_error_code = "model_not_found"
                else:
                    http_error_code = "http_error"
            else:
                http_error_code = "http_error"
        except urllib.error.URLError:
            logger.warning(
                "ollama_request_failed",
                model=self.model,
                path=path,
                timeout_seconds=self.timeout_seconds,
                error_code="connection_failed",
                duration_ms=round((perf_counter() - started_at) * 1000),
            )

            msg = "Could not connect to Ollama."
            raise OllamaClientError(
                msg,
                hint=_ollama_connection_hint(base_url=self.base_url),
            ) from None
        except TimeoutError:
            logger.warning(
                "ollama_request_failed",
                model=self.model,
                path=path,
                timeout_seconds=self.timeout_seconds,
                reason="timeout",
                duration_ms=round((perf_counter() - started_at) * 1000),
            )

            raise OllamaClientError(
                "Ollama request timed out.",
                hint=(
                    "Try increasing the Ollama timeout or using a "
                    "smaller/faster model."
                ),
            ) from None

        if http_error_status is not None and http_error_code is not None:
            logger.warning(
                "ollama_request_failed",
                model=self.model,
                path=path,
                timeout_seconds=self.timeout_seconds,
                http_status=http_error_status,
                error_code=http_error_code,
                duration_ms=round((perf_counter() - started_at) * 1000),
            )
            if http_error_code == "model_not_found":
                raise LlmModelNotFoundError(self.model)
            if http_error_code == "error_response_too_large":
                msg = "Ollama error response exceeds the size limit."
                raise OllamaClientError(msg)

            msg = f"Ollama request failed with HTTP {http_error_status}."
            raise OllamaClientError(msg)

        if raw_body_bytes is None:
            msg = "Ollama returned no response."
            raise OllamaClientError(msg)

        if len(raw_body_bytes) > _MAX_HTTP_RESPONSE_BYTES:
            logger.warning(
                "ollama_request_failed",
                model=self.model,
                path=path,
                timeout_seconds=self.timeout_seconds,
                error_code="response_too_large",
                duration_ms=round((perf_counter() - started_at) * 1000),
            )
            msg = "Ollama response exceeds the size limit."
            raise OllamaClientError(msg)

        try:
            raw_body = raw_body_bytes.decode("utf-8")
        except UnicodeDecodeError:
            msg = "Ollama returned invalid UTF-8 data."
            raise OllamaClientError(msg) from None

        json_error = False
        try:
            parsed = json.loads(raw_body)
        except (ValueError, RecursionError):
            json_error = True

        if json_error:
            msg = "Ollama returned invalid JSON."
            raise OllamaClientError(msg) from None

        if not isinstance(parsed, dict):
            msg = "Ollama returned non-object JSON response."
            raise OllamaClientError(msg)

        logger.info(
            "ollama_request_completed",
            model=self.model,
            path=path,
            timeout_seconds=self.timeout_seconds,
            response_size_bytes=len(raw_body.encode("utf-8")),
            duration_ms=round((perf_counter() - started_at) * 1000),
        )

        return parsed


def _extract_ollama_error_message(error_body: str) -> str:
    try:
        parsed = json.loads(error_body)
    except (ValueError, RecursionError):
        return error_body

    if not isinstance(parsed, dict):
        return error_body

    error_message = parsed.get("error")

    if isinstance(error_message, str):
        return error_message

    return error_body


def _ollama_connection_hint(*, base_url: str) -> str:
    hostname = urlsplit(base_url).hostname
    is_local = hostname == "localhost" or (
        hostname is not None and hostname.endswith(".localhost")
    )

    if hostname is not None and not is_local:
        try:
            is_local = ip_address(hostname).is_loopback
        except ValueError:
            pass

    if is_local:
        return "Start Ollama with `ollama serve` and check its configured URL."

    return (
        "Check that the configured Ollama URL is correct and the server "
        "is reachable."
    )


def _extract_missing_model(error_message: str) -> str | None:
    prefix = "model '"
    suffix = "' not found"

    if not error_message.startswith(prefix):
        return None

    if not error_message.endswith(suffix):
        return None

    return error_message.removeprefix(prefix).removesuffix(suffix)


def _extract_usage_details(
    response_data: dict[str, object],
) -> dict[str, int] | None:
    prompt_tokens = response_data.get("prompt_eval_count")
    completion_tokens = response_data.get("eval_count")

    if not isinstance(prompt_tokens, int) or not isinstance(
        completion_tokens,
        int,
    ):
        return None

    return {
        "input": prompt_tokens,
        "output": completion_tokens,
        "total": prompt_tokens + completion_tokens,
    }


def _coerce_model_parameters(
    options: dict[str, object],
) -> dict[str, Any] | None:
    if not options:
        return None

    return {
        key: value
        for key, value in options.items()
        if isinstance(value, str | int | float | bool)
    }


def _generation_error_code(error: Exception) -> str:
    if isinstance(error, LlmModelNotFoundError):
        return "model_not_found"

    if isinstance(error, TimeoutError):
        return "timeout"

    if isinstance(error, OllamaClientError):
        return "request_failed"

    return "invalid_response"
