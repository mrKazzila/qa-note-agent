from __future__ import annotations

import urllib.error
import urllib.request
from contextlib import contextmanager
from email.message import Message
from io import BytesIO
from typing import Any

import pytest

from qa_note_agent.application.dtos.llm import LlmGenerateRequest
from qa_note_agent.infrastructure.llm import ollama_client as ollama_module
from qa_note_agent.infrastructure.llm.errors import OllamaClientError
from qa_note_agent.infrastructure.llm.ollama_client import OllamaLlmClient


class _RecordingObservation:
    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []

    def update(self, **payload: Any) -> None:
        self.payloads.append(payload)


class _RecordingTracer:
    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []
        self.exceptions: list[BaseException | None] = []
        self.observation = _RecordingObservation()

    @contextmanager
    def start_generation(self, **payload: Any) -> Any:
        self.payloads.append(payload)
        try:
            yield self.observation
        except BaseException as error:
            self.exceptions.append(error)
            raise
        else:
            self.exceptions.append(None)


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.read_size: int | None = None

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def read(self, size: int = -1, /) -> bytes:
        self.read_size = size
        return self.body[:size]


class _RecordingReader:
    def __init__(self, body: bytes) -> None:
        self._stream = BytesIO(body)
        self.read_size: int | None = None
        self.bytes_read = 0

    def read(self, size: int = -1) -> bytes:
        self.read_size = size
        response = self._stream.read(size)
        self.bytes_read = len(response)
        return response

    def close(self) -> None:
        self._stream.close()


def test_remote_connection_error_suggests_checking_server_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_request(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise urllib.error.URLError("Name or service not known")

    monkeypatch.setattr(urllib.request, "urlopen", fail_request)
    client = OllamaLlmClient(base_url="https://ollama.example.invalid")

    with pytest.raises(OllamaClientError) as error:
        client._post_json(path="/api/generate", payload={})

    assert error.value.message == "Could not connect to Ollama."
    assert error.value.hint == (
        "Check that the configured Ollama URL is correct and the server "
        "is reachable."
    )


def test_generate_exports_only_safe_metrics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracer = _RecordingTracer()

    def successful_response(
        self: OllamaLlmClient,
        *,
        path: str,
        payload: dict[str, object],
    ) -> dict[str, object]:
        del self, path, payload
        return {
            "response": "private-model-output",
            "prompt_eval_count": 11,
            "eval_count": 7,
            "total_duration": 123,
        }

    monkeypatch.setattr(
        OllamaLlmClient,
        "_post_json",
        successful_response,
    )
    client = OllamaLlmClient(
        model="private-model-name",
        tracer=tracer,  # ty: ignore[invalid-argument-type]
    )

    response = client.generate(
        LlmGenerateRequest(
            prompt="private-repository-diff",
            system_prompt="private-system-prompt",
            options={"temperature": 0.1},
        ),
    )

    assert response.text == "private-model-output"
    assert "private-model-output" not in repr(tracer.payloads)
    assert "private-repository-diff" not in repr(tracer.payloads)
    assert tracer.exceptions == [None]


def test_generate_does_not_export_failure_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracer = _RecordingTracer()

    def fail_request(
        self: OllamaLlmClient,
        *,
        path: str,
        payload: dict[str, object],
    ) -> dict[str, object]:
        del self, path, payload
        raise OllamaClientError("private-response-error")

    monkeypatch.setattr(OllamaLlmClient, "_post_json", fail_request)
    client = OllamaLlmClient(tracer=tracer)  # ty: ignore[invalid-argument-type]

    with pytest.raises(OllamaClientError, match="private-response-error"):
        client.generate(
            LlmGenerateRequest(
                prompt="private-request",
                system_prompt="private-instructions",
            ),
        )

    assert "private-request" not in repr(tracer.payloads)
    assert "private-response-error" not in repr(tracer.observation.payloads)
    assert tracer.exceptions == [None]


def test_generate_forwards_json_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_payload: dict[str, object] = {}

    def successful_response(
        self: OllamaLlmClient,
        *,
        path: str,
        payload: dict[str, object],
    ) -> dict[str, object]:
        del self, path
        captured_payload.update(payload)
        return {"response": "{}"}

    monkeypatch.setattr(OllamaLlmClient, "_post_json", successful_response)
    response_schema: dict[str, object] = {
        "type": "object",
        "properties": {"findings": {"type": "array"}},
    }

    OllamaLlmClient().generate(
        LlmGenerateRequest(
            prompt="request",
            format=response_schema,
        ),
    )

    assert captured_payload["format"] == response_schema


def test_post_json_limits_response_body_and_hides_invalid_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _FakeResponse(b"private-marker" * 100_000)

    def return_large_response(
        *args: object,
        **kwargs: object,
    ) -> _FakeResponse:
        del args, kwargs
        return response

    monkeypatch.setattr(urllib.request, "urlopen", return_large_response)
    client = OllamaLlmClient()

    with pytest.raises(OllamaClientError) as error:
        client._post_json(path="/api/generate", payload={})

    assert error.value.message == "Ollama response exceeds the size limit."
    assert response.read_size == ollama_module._MAX_HTTP_RESPONSE_BYTES + 1
    assert "private-marker" not in str(error.value)


def test_post_json_invalid_response_does_not_expose_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _FakeResponse(b"private-invalid-response")

    def return_invalid_response(
        *args: object,
        **kwargs: object,
    ) -> _FakeResponse:
        del args, kwargs
        return response

    monkeypatch.setattr(urllib.request, "urlopen", return_invalid_response)

    with pytest.raises(OllamaClientError) as error:
        OllamaLlmClient()._post_json(path="/api/generate", payload={})

    assert error.value.message == "Ollama returned invalid JSON."
    assert error.value.__cause__ is None
    assert error.value.__context__ is None
    assert "private-invalid-response" not in str(error.value)


def test_http_error_log_does_not_include_response_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logged: list[dict[str, object]] = []

    def fail_request(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise urllib.error.HTTPError(
            url="http://localhost:11434/api/generate",
            code=500,
            msg="Internal Server Error",
            hdrs=Message(),
            fp=BytesIO(b'{"error":"private-response-body"}'),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fail_request)

    def warning(event: str, **fields: object) -> None:
        del event
        logged.append(fields)

    monkeypatch.setattr(
        ollama_module.logger,
        "warning",
        warning,
    )

    with pytest.raises(OllamaClientError) as error:
        OllamaLlmClient()._post_json(
            path="/api/generate",
            payload={},
        )

    assert len(logged) == 1
    assert "private-response-body" not in repr(logged)
    assert "private-response-body" not in str(error.value)
    assert error.value.__cause__ is None
    assert error.value.__context__ is None


def test_http_error_body_is_read_with_a_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = _RecordingReader(b"private-marker" * 100_000)

    def fail_request(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise urllib.error.HTTPError(
            url="http://localhost:11434/api/generate",
            code=500,
            msg="Internal Server Error",
            hdrs=Message(),
            fp=body,  # ty: ignore[invalid-argument-type]
        )

    monkeypatch.setattr(urllib.request, "urlopen", fail_request)

    with pytest.raises(OllamaClientError) as error:
        OllamaLlmClient()._post_json(
            path="/api/generate",
            payload={},
        )

    assert error.value.message == (
        "Ollama error response exceeds the size limit."
    )
    assert body.read_size == ollama_module._MAX_HTTP_RESPONSE_BYTES + 1
    assert body.bytes_read == ollama_module._MAX_HTTP_RESPONSE_BYTES + 1
    assert "private-marker" not in str(error.value)
    assert error.value.__cause__ is None
    assert error.value.__context__ is None
