from __future__ import annotations

import json
from collections.abc import Sequence
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from qa_note_agent.application.dtos.llm import (
    LlmGenerateRequest,
    LlmGenerateResponse,
)
from qa_note_agent.application.dtos.qa_note_context import QaNoteContextChunk
from qa_note_agent.application.dtos.qa_note_generation import (
    ChunkAnalysis,
    ChunkAnalysisResponse,
    QaNoteDraft,
    QaNoteDraftItem,
    QaNoteDraftItemResponse,
    QaNoteDraftResponse,
    VerifiedFinding,
)
from qa_note_agent.application.errors import (
    QaNoteGuardrailCode,
    QaNoteGuardrailError,
    QaNoteGuardrailStage,
)
from qa_note_agent.application.ports.llm import LlmClient
from qa_note_agent.application.services.qa_note_prompts import (
    QA_NOTE_CHUNK_SYSTEM_PROMPT,
    QA_NOTE_SYNTHESIS_SYSTEM_PROMPT,
    build_chunk_analysis_prompt,
    build_verified_findings_prompt,
)

MAX_MODEL_RESPONSE_BYTES = 1_000_000
MAX_FINAL_PROMPT_BYTES = 128_000
MAX_TOTAL_FINDINGS = 200
_ResponseModel = TypeVar("_ResponseModel", bound=BaseModel)


class GuardedQaLlm:
    """Call the LLM and validate both QA-generation stages locally."""

    def __init__(
        self,
        *,
        llm_client: LlmClient,
        max_final_prompt_bytes: int = MAX_FINAL_PROMPT_BYTES,
        max_total_findings: int = MAX_TOTAL_FINDINGS,
        max_response_bytes: int = MAX_MODEL_RESPONSE_BYTES,
    ) -> None:
        self._llm_client = llm_client
        self._max_final_prompt_bytes = max_final_prompt_bytes
        self._max_total_findings = max_total_findings
        self._max_response_bytes = max_response_bytes

    def analyze_chunk(
        self,
        chunk: QaNoteContextChunk,
        *,
        options: dict[str, object] | None = None,
    ) -> ChunkAnalysis:
        response = self._llm_client.generate(
            LlmGenerateRequest(
                system_prompt=QA_NOTE_CHUNK_SYSTEM_PROMPT,
                prompt=build_chunk_analysis_prompt(chunk=chunk),
                options=options,
                format=ChunkAnalysisResponse.model_json_schema(),
            ),
        )
        parsed = self._parse_response(
            response=response,
            response_model=ChunkAnalysisResponse,
            stage="analysis",
            chunk_index=chunk.index,
        )

        allowed_paths = set(chunk.files)
        findings: list[VerifiedFinding] = []
        for finding_index, finding in enumerate(parsed.findings, start=1):
            if finding.source_path not in allowed_paths:
                raise QaNoteGuardrailError(
                    code="unknown_source",
                    stage="analysis",
                    chunk_index=chunk.index,
                )

            findings.append(
                VerifiedFinding(
                    id=f"F{chunk.index}-{finding_index}",
                    category=finding.category,
                    text=finding.text,
                    source_path=finding.source_path,
                    chunk_index=chunk.index,
                ),
            )

        return ChunkAnalysis(findings=tuple(findings))

    def synthesize(
        self,
        analyses: Sequence[ChunkAnalysis],
        *,
        options: dict[str, object] | None = None,
    ) -> QaNoteDraft:
        findings = tuple(
            finding for analysis in analyses for finding in analysis.findings
        )
        if len(findings) > self._max_total_findings:
            raise QaNoteGuardrailError(
                code="limit_exceeded",
                stage="synthesis",
            )

        finding_ids = {finding.id for finding in findings}
        if len(finding_ids) != len(findings):
            raise QaNoteGuardrailError(
                code="invalid_schema",
                stage="synthesis",
            )

        prompt = build_verified_findings_prompt(findings=findings)
        system_prompt = QA_NOTE_SYNTHESIS_SYSTEM_PROMPT
        response_format = QaNoteDraftResponse.model_json_schema()
        total_input_bytes = (
            len(prompt.encode("utf-8"))
            + len(
                system_prompt.encode("utf-8"),
            )
            + len(
                json.dumps(response_format, ensure_ascii=True).encode("utf-8"),
            )
        )
        if total_input_bytes > self._max_final_prompt_bytes:
            raise QaNoteGuardrailError(
                code="prompt_too_large",
                stage="synthesis",
            )

        response = self._llm_client.generate(
            LlmGenerateRequest(
                system_prompt=system_prompt,
                prompt=prompt,
                options=options,
                format=response_format,
            ),
        )
        parsed = self._parse_response(
            response=response,
            response_model=QaNoteDraftResponse,
            stage="synthesis",
        )

        for section in _DRAFT_SECTIONS:
            for item in getattr(parsed, section):
                if not set(item.finding_ids).issubset(finding_ids):
                    raise QaNoteGuardrailError(
                        code="unknown_finding",
                        stage="synthesis",
                    )

        return QaNoteDraft(
            summary=_to_draft_items(parsed.summary),
            what_changed=_to_draft_items(parsed.what_changed),
            what_to_test=_to_draft_items(parsed.what_to_test),
            regression_risks=_to_draft_items(parsed.regression_risks),
            edge_cases=_to_draft_items(parsed.edge_cases),
            notes=_to_draft_items(parsed.notes),
        )

    def _parse_response(
        self,
        *,
        response: LlmGenerateResponse,
        response_model: type[_ResponseModel],
        stage: QaNoteGuardrailStage,
        chunk_index: int | None = None,
    ) -> _ResponseModel:
        failure_code: QaNoteGuardrailCode | None = None
        parsed_json: object = None

        try:
            response_size = len(response.text.encode("utf-8"))
        except UnicodeEncodeError:
            failure_code = "invalid_json"
        else:
            if response_size > self._max_response_bytes:
                failure_code = "response_too_large"

        if failure_code is None:
            try:
                parsed_json = json.loads(response.text)
            except (ValueError, RecursionError):
                failure_code = "invalid_json"

        parsed_response: _ResponseModel | None = None
        if failure_code is None:
            try:
                parsed_response = response_model.model_validate(
                    parsed_json,
                    strict=True,
                )
            except (ValidationError, RecursionError):
                failure_code = "invalid_schema"

        if failure_code is not None:
            raise QaNoteGuardrailError(
                code=failure_code,
                stage=stage,
                chunk_index=chunk_index,
            )

        assert parsed_response is not None
        return parsed_response


_DRAFT_SECTIONS = (
    "summary",
    "what_changed",
    "what_to_test",
    "regression_risks",
    "edge_cases",
    "notes",
)


def _to_draft_items(
    items: Sequence[QaNoteDraftItemResponse],
) -> tuple[QaNoteDraftItem, ...]:
    return tuple(
        QaNoteDraftItem(
            text=item.text,
            finding_ids=tuple(item.finding_ids),
        )
        for item in items
    )
