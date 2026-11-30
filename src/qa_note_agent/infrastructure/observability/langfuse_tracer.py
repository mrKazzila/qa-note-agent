from __future__ import annotations

import math
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from types import TracebackType
from typing import Any

import structlog
from langfuse import Langfuse

from qa_note_agent.application.ports.tracing import (
    NullTracer,
    TraceHandle,
    Tracer,
)
from qa_note_agent.infrastructure.config.langfuse import LangfuseSettings

logger = structlog.get_logger(__name__)

_NUMERIC_TRACE_FIELDS = frozenset(
    {
        "max_chunk_chars",
        "map_temperature",
        "reduce_temperature",
        "map_num_predict",
        "reduce_num_predict",
        "changed_files_count",
        "chunk_count",
        "eval_count",
        "prompt_eval_count",
        "total_duration",
        "duration_ms",
    },
)
_BOOLEAN_TRACE_FIELDS = frozenset(
    {"context_truncated", "used_llm"},
)
_FIXED_TRACE_VALUES = {
    "provider": frozenset({"ollama"}),
    "path": frozenset({"/api/generate"}),
    "error_code": frozenset(
        {
            "request_failed",
            "model_not_found",
            "connection_failed",
            "timeout",
            "invalid_response",
        },
    ),
}
_MODEL_PARAMETER_FIELDS = frozenset(
    {
        "temperature",
        "top_p",
        "top_k",
        "num_predict",
        "repeat_penalty",
        "seed",
    },
)
_USAGE_FIELDS = frozenset({"input", "output", "total"})
_SAFE_OBSERVATION_NAMES = frozenset(
    {"qa-note.generate", "ollama.generate"},
)


@dataclass(slots=True)
class LangfuseTraceHandle(TraceHandle):
    def update(
        self,
        *,
        input_data: Any | None = None,
        output: Any | None = None,
        metadata: Any | None = None,
        model: str | None = None,
        model_parameters: dict[str, Any] | None = None,
        usage_details: dict[str, int] | None = None,
        status_message: str | None = None,
    ) -> None:
        if self._observation is None:
            return

        payload: dict[str, Any] = {}

        del input_data, model, status_message

        if output is not None:
            payload["output"] = _sanitize_for_tracing(output)
        if metadata is not None:
            payload["metadata"] = _sanitize_for_tracing(metadata)
        if model_parameters is not None:
            safe_parameters = _sanitize_model_parameters(model_parameters)
            if safe_parameters:
                payload["model_parameters"] = safe_parameters
        if usage_details is not None:
            safe_usage = {
                key: value
                for key, value in usage_details.items()
                if key in _USAGE_FIELDS
                and isinstance(value, int)
                and not isinstance(value, bool)
            }
            if safe_usage:
                payload["usage_details"] = safe_usage

        if payload:
            self._observation.update(**payload)


class LangfuseTracer:
    """Langfuse-backed tracing helper."""

    def __init__(self, client: Langfuse) -> None:
        self._client = client

    @contextmanager
    def start_span(
        self,
        *,
        name: str,
        input_data: Any | None = None,
        metadata: Any | None = None,
    ) -> Iterator[TraceHandle]:
        with self._client.start_as_current_observation(
            name=_safe_observation_name(name),
            as_type="span",
            metadata=_sanitize_for_tracing(metadata),
        ) as observation:
            del input_data
            caught_error: BaseException | None = None
            error_traceback: TracebackType | None = None
            try:
                yield LangfuseTraceHandle(observation)
            except BaseException as error:
                caught_error = error
                error_traceback = error.__traceback__

        if caught_error is not None:
            raise caught_error.with_traceback(error_traceback) from None

    @contextmanager
    def start_generation(
        self,
        *,
        name: str,
        model: str,
        input_data: Any | None = None,
        metadata: Any | None = None,
        model_parameters: dict[str, Any] | None = None,
    ) -> Iterator[TraceHandle]:
        with self._client.start_as_current_observation(
            name=_safe_observation_name(name),
            as_type="generation",
            model="ollama",
            metadata=_sanitize_for_tracing(metadata),
        ) as observation:
            del input_data, model
            caught_error: BaseException | None = None
            error_traceback: TracebackType | None = None
            try:
                safe_parameters = _sanitize_model_parameters(
                    model_parameters,
                )
                if safe_parameters:
                    observation.update(model_parameters=safe_parameters)
                yield LangfuseTraceHandle(observation)
            except BaseException as error:
                caught_error = error
                error_traceback = error.__traceback__

        if caught_error is not None:
            raise caught_error.with_traceback(error_traceback) from None

    def flush(self) -> None:
        try:
            self._client.flush()
        except Exception as error:
            logger.warning(
                "langfuse_flush_failed",
                error_type=type(error).__name__,
            )

    def get_current_trace_id(self) -> str | None:
        return self._client.get_current_trace_id()

    def get_current_trace_url(self) -> str | None:
        return self._client.get_trace_url()


def create_tracer(settings: LangfuseSettings) -> Tracer:
    """Create a Langfuse tracer or a no-op fallback."""
    if not settings.enabled:
        logger.debug("langfuse_tracing_disabled")
        return NullTracer()

    if not settings.is_configured():
        logger.info(
            "langfuse_tracing_not_configured",
            base_url=settings.base_url,
            environment=settings.environment,
        )
        return NullTracer()

    secret_key = settings.secret_key
    assert secret_key is not None
    client = Langfuse(
        public_key=settings.public_key,
        secret_key=secret_key.get_secret_value(),
        base_url=settings.base_url,
        environment=settings.environment,
        sample_rate=settings.sample_rate,
        debug=settings.debug,
    )

    return LangfuseTracer(client=client)


def _sanitize_for_tracing(value: Any) -> Any:
    if not isinstance(value, dict):
        return None

    sanitized: dict[str, int | float | bool | str] = {}
    for key, nested_value in value.items():
        if not isinstance(key, str):
            continue

        if key in _NUMERIC_TRACE_FIELDS:
            if _is_finite_number(nested_value):
                sanitized[key] = nested_value
            continue

        if key in _BOOLEAN_TRACE_FIELDS and isinstance(nested_value, bool):
            sanitized[key] = nested_value
            continue

        allowed_values = _FIXED_TRACE_VALUES.get(key)
        if (
            allowed_values is not None
            and isinstance(nested_value, str)
            and nested_value in allowed_values
        ):
            sanitized[key] = nested_value

    return sanitized


def _sanitize_model_parameters(
    parameters: dict[str, Any] | None,
) -> dict[str, str | None | int | float | list[str]]:
    if parameters is None:
        return {}

    return {
        key: value
        for key, value in parameters.items()
        if key in _MODEL_PARAMETER_FIELDS and _is_finite_number(value)
    }


def _safe_observation_name(name: str) -> str:
    if name in _SAFE_OBSERVATION_NAMES:
        return name

    return "qa-note.generate"


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)
