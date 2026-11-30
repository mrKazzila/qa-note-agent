from __future__ import annotations

from typing import Literal

QaNoteGuardrailCode = Literal[
    "invalid_json",
    "invalid_schema",
    "unknown_source",
    "unknown_finding",
    "prompt_too_large",
    "response_too_large",
    "limit_exceeded",
]
QaNoteGuardrailStage = Literal["analysis", "synthesis"]


class QaNoteAgentError(Exception):
    """Base class for expected application errors."""

    exit_code: int = 1

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


class QaNoteGuardrailError(QaNoteAgentError):
    """Raised when model output fails local QA-generation checks."""

    def __init__(
        self,
        *,
        code: QaNoteGuardrailCode,
        stage: QaNoteGuardrailStage,
        chunk_index: int | None = None,
    ) -> None:
        location = f" chunk {chunk_index}" if chunk_index is not None else ""
        super().__init__(
            f"QA note generation stopped by guardrail: "
            f"{stage}{location} ({code}).",
        )
        self.code = code
        self.stage = stage
        self.chunk_index = chunk_index
