from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from qa_note_agent.application.dtos.qa_note import QaNote
from qa_note_agent.application.dtos.qa_note_context import (
    QaNoteContextChunkSet,
)
from qa_note_agent.application.dtos.qa_note_generation import VerifiedFinding
from qa_note_agent.application.services.guarded_qa_llm import GuardedQaLlm
from qa_note_agent.application.services.qa_note_renderer import (
    render_qa_note_draft,
)

GenerationProgressStage = Literal["chunk", "final"]
GenerationProgressCallback = Callable[
    [GenerationProgressStage, int, int],
    None,
]


class QaNoteGenerator:
    """Generate a QA note by analyzing chunks and combining findings."""

    def __init__(self, guarded_qa_llm: GuardedQaLlm) -> None:
        self._guarded_qa_llm = guarded_qa_llm

    def generate(
        self,
        *,
        chunk_set: QaNoteContextChunkSet,
        map_temperature: float,
        reduce_temperature: float,
        map_num_predict: int,
        reduce_num_predict: int,
        progress_callback: GenerationProgressCallback | None = None,
    ) -> QaNote:
        analyses = []
        verified_findings: list[VerifiedFinding] = []
        chunk_count = len(chunk_set.chunks)

        for index, chunk in enumerate(chunk_set.chunks, start=1):
            if progress_callback is not None:
                progress_callback("chunk", index, chunk_count)
            analysis = self._guarded_qa_llm.analyze_chunk(
                chunk,
                options={
                    "temperature": map_temperature,
                    "num_predict": map_num_predict,
                },
            )
            analyses.append(analysis)
            verified_findings.extend(analysis.findings)

        if progress_callback is not None:
            final_step = chunk_count + 1
            progress_callback("final", final_step, final_step)
        draft = self._guarded_qa_llm.synthesize(
            tuple(analyses),
            options={
                "temperature": reduce_temperature,
                "num_predict": reduce_num_predict,
            },
        )

        return QaNote(
            content=render_qa_note_draft(
                draft=draft,
                findings=tuple(verified_findings),
                was_context_truncated=chunk_set.is_truncated,
            ),
            chunks_count=len(chunk_set.chunks),
            was_context_truncated=chunk_set.is_truncated,
        )
