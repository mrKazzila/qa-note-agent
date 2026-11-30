from __future__ import annotations

from contextlib import contextmanager
from typing import Any

import pytest
from pydantic import SecretStr

from qa_note_agent.infrastructure.config.langfuse import LangfuseSettings
from qa_note_agent.infrastructure.observability import (
    langfuse_tracer as langfuse_tracing,
)


class _FakeObservation:
    def __init__(self) -> None:
        self.payloads: list[dict[str, object]] = []

    def update(self, **payload: object) -> None:
        self.payloads.append(payload)


class _FailingClient:
    def flush(self) -> None:
        msg = "401 Unauthorized secret-marker"
        raise RuntimeError(msg)


class _RecordingClient:
    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []
        self.exceptions: list[BaseException | None] = []

    @contextmanager
    def start_as_current_observation(
        self,
        **payload: Any,
    ) -> Any:
        self.payloads.append(payload)
        try:
            yield _FakeObservation()
        except BaseException as error:
            self.exceptions.append(error)
            raise
        else:
            self.exceptions.append(None)


def test_create_tracer_returns_null_tracer_when_not_configured() -> None:
    tracer = langfuse_tracing.create_tracer(
        LangfuseSettings(
            enabled=True,
            public_key=None,
            secret_key=None,
        ),
    )

    assert isinstance(tracer, langfuse_tracing.NullTracer)


def test_create_tracer_reveals_secret_only_to_sdk_initialization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "langfuse-secret-marker"
    captured: list[dict[str, object]] = []

    class _FakeLangfuse:
        def __init__(self, **kwargs: object) -> None:
            captured.append(kwargs)

    monkeypatch.setattr(langfuse_tracing, "Langfuse", _FakeLangfuse)
    settings = LangfuseSettings(
        enabled=True,
        public_key="public-key",
        secret_key=SecretStr(secret),
    )

    tracer = langfuse_tracing.create_tracer(settings)

    assert isinstance(tracer, langfuse_tracing.LangfuseTracer)
    assert captured[0]["secret_key"] == secret
    assert secret not in repr(settings)


def test_create_tracer_treats_empty_secret_as_not_configured() -> None:
    tracer = langfuse_tracing.create_tracer(
        LangfuseSettings(
            enabled=True,
            public_key="public-key",
            secret_key=SecretStr(""),
        ),
    )

    assert isinstance(tracer, langfuse_tracing.NullTracer)


def test_sanitize_for_tracing_keeps_only_allowlisted_metrics() -> None:
    payload = {
        "prompt": "secret-marker",
        "changed_files_count": 3,
        "chunk_count": 2,
        "context_truncated": True,
        "used_llm": False,
        "error_code": "request_failed",
        "duration_ms": float("nan"),
        "unknown_metric": 1,
    }

    sanitized = langfuse_tracing._sanitize_for_tracing(payload)

    assert sanitized == {
        "changed_files_count": 3,
        "chunk_count": 2,
        "context_truncated": True,
        "used_llm": False,
        "error_code": "request_failed",
    }


def test_trace_handle_update_drops_text_and_unknown_fields() -> None:
    observation = _FakeObservation()
    handle = langfuse_tracing.LangfuseTraceHandle(
        _observation=observation,
    )

    handle.update(
        input_data={"prompt": "secret-marker"},
        output={"used_llm": True, "response": "secret-marker"},
        metadata={"provider": "ollama", "error_code": "request_failed"},
        model="private-model-name",
        model_parameters={"temperature": 0.1, "custom": "secret-marker"},
        usage_details={"input": 10, "output": 20, "unexpected": 30},
        status_message="secret-marker",
    )

    assert observation.payloads == [
        {
            "output": {"used_llm": True},
            "metadata": {
                "provider": "ollama",
                "error_code": "request_failed",
            },
            "model_parameters": {"temperature": 0.1},
            "usage_details": {"input": 10, "output": 20},
        },
    ]


def test_start_span_does_not_export_input_or_sensitive_metadata() -> None:
    client = _RecordingClient()
    tracer = langfuse_tracing.LangfuseTracer(client=client)  # ty: ignore[invalid-argument-type]

    with tracer.start_span(
        name="qa-note.generate",
        input_data={"repo_path": "/private/repository"},
        metadata={"chunk_count": 1, "branch": "private-branch"},
    ):
        pass

    assert client.payloads == [
        {
            "name": "qa-note.generate",
            "as_type": "span",
            "metadata": {"chunk_count": 1},
        },
    ]


def _raise_in_observation(
    tracer: langfuse_tracing.LangfuseTracer,
    observation_type: str,
) -> None:
    if observation_type == "span":
        with tracer.start_span(name="qa-note.generate"):
            raise RuntimeError("private-error-marker")
    else:
        with tracer.start_generation(
            name="ollama.generate",
            model="private-model",
            input_data="private-input",
        ):
            raise RuntimeError("private-error-marker")


@pytest.mark.parametrize("observation_type", ["span", "generation"])
def test_observation_does_not_capture_exception_in_sdk_context(
    observation_type: str,
) -> None:
    client = _RecordingClient()
    tracer = langfuse_tracing.LangfuseTracer(client=client)  # ty: ignore[invalid-argument-type]

    with pytest.raises(RuntimeError, match="private-error-marker"):
        _raise_in_observation(tracer, observation_type)

    assert client.exceptions == [None]
    assert "private-error-marker" not in repr(client.payloads)


def test_langfuse_tracer_flush_does_not_log_error_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logged: list[dict[str, object]] = []

    def warning(event: str, **fields: object) -> None:
        del event
        logged.append(fields)

    monkeypatch.setattr(
        langfuse_tracing.logger,
        "warning",
        warning,
    )
    tracer = langfuse_tracing.LangfuseTracer(
        client=_FailingClient(),  # ty: ignore[invalid-argument-type]
    )

    tracer.flush()

    assert logged == [{"error_type": "RuntimeError"}]
