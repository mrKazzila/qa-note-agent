from __future__ import annotations

from pathlib import Path
from time import perf_counter

import structlog

from qa_note_agent.application.dtos.qa_note import QaNote
from qa_note_agent.application.ports.tracing import NullTracer, Tracer
from qa_note_agent.application.services.qa_note_generator import (
    GenerationProgressCallback,
    QaNoteGenerator,
)
from qa_note_agent.application.services.qa_note_renderer import (
    render_empty_changes_qa_note,
)
from qa_note_agent.application.use_cases.analyze_branch_changes import (
    AnalyzeBranchChangesUseCase,
)
from qa_note_agent.application.use_cases.build_qa_note_context_chunks import (
    BuildQaNoteContextChunksUseCase,
)

logger = structlog.get_logger(__name__)


class GenerateQaNoteUseCase:
    """Generate QA note from local Git branch changes."""

    def __init__(
        self,
        analyze_branch_changes_use_case: AnalyzeBranchChangesUseCase,
        build_qa_note_context_chunks_use_case: BuildQaNoteContextChunksUseCase,
        qa_note_generator: QaNoteGenerator,
        tracer: Tracer = NullTracer(),
    ) -> None:
        self._analyze_branch_changes_use_case = analyze_branch_changes_use_case
        self._build_qa_note_context_chunks_use_case = (
            build_qa_note_context_chunks_use_case
        )
        self._qa_note_generator = qa_note_generator
        self._tracer = tracer

    def execute(
        self,
        *,
        repo_path: Path,
        base_ref: str,
        head_ref: str = "HEAD",
        max_chunk_chars: int = 12_000,
        map_temperature: float = 0.1,
        reduce_temperature: float = 0.2,
        map_num_predict: int = 800,
        reduce_num_predict: int = 1_400,
        progress_callback: GenerationProgressCallback | None = None,
    ) -> QaNote:
        started_at = perf_counter()
        base_log = logger.bind(
            repo_path=str(repo_path),
            base_ref=base_ref,
            head_ref=head_ref,
        )

        try:
            with self._tracer.start_span(
                name="qa-note.generate",
                metadata={
                    "max_chunk_chars": max_chunk_chars,
                    "map_temperature": map_temperature,
                    "reduce_temperature": reduce_temperature,
                    "map_num_predict": map_num_predict,
                    "reduce_num_predict": reduce_num_predict,
                },
            ) as trace:
                log = base_log.bind(
                    langfuse_trace_id=self._tracer.get_current_trace_id(),
                    langfuse_trace_url=self._tracer.get_current_trace_url(),
                )
                log.info(
                    "qa_note_generation_started",
                    max_chunk_chars=max_chunk_chars,
                    map_temperature=map_temperature,
                    reduce_temperature=reduce_temperature,
                    map_num_predict=map_num_predict,
                    reduce_num_predict=reduce_num_predict,
                )

                chunk_set = None
                try:
                    with self._analyze_branch_changes_use_case.stream(
                        repo_path=repo_path,
                        base_ref=base_ref,
                        head_ref=head_ref,
                    ) as (changes, patch_stream):
                        build_chunks = (
                            self._build_qa_note_context_chunks_use_case
                        )
                        chunk_set = build_chunks.execute_stream(
                            changes=changes,
                            patch_stream=patch_stream,
                            max_chunk_chars=max_chunk_chars,
                        )
                except BaseException:
                    if chunk_set is not None:
                        chunk_set.close()
                    raise

                assert chunk_set is not None
                with chunk_set:
                    has_no_patch = (
                        len(chunk_set.chunks) == 1
                        and not chunk_set.chunks[0].files
                        and chunk_set.chunks[0].title == "No patch"
                    )
                    if changes.stats.files_changed == 0 and has_no_patch:
                        qa_note = QaNote(
                            content=render_empty_changes_qa_note(
                                base_ref=base_ref,
                                head_ref=head_ref,
                            ),
                            chunks_count=0,
                            was_context_truncated=False,
                        )
                        duration_ms = round(
                            (perf_counter() - started_at) * 1000,
                        )
                        trace.update(
                            output={
                                "changed_files_count": 0,
                                "chunk_count": 0,
                                "context_truncated": False,
                                "used_llm": False,
                                "duration_ms": duration_ms,
                            },
                        )
                        log.info(
                            "qa_note_generation_completed",
                            duration_ms=duration_ms,
                            changed_files_count=0,
                            chunk_count=0,
                            context_truncated=False,
                            used_llm=False,
                        )
                        return qa_note

                    qa_note = self._qa_note_generator.generate(
                        chunk_set=chunk_set,
                        map_temperature=map_temperature,
                        reduce_temperature=reduce_temperature,
                        map_num_predict=map_num_predict,
                        reduce_num_predict=reduce_num_predict,
                        progress_callback=progress_callback,
                    )
                    duration_ms = round(
                        (perf_counter() - started_at) * 1000,
                    )
                    trace.update(
                        output={
                            "changed_files_count": changes.stats.files_changed,
                            "chunk_count": len(chunk_set.chunks),
                            "context_truncated": chunk_set.is_truncated,
                            "used_llm": True,
                            "duration_ms": duration_ms,
                        },
                    )
                    log.info(
                        "qa_note_generation_completed",
                        duration_ms=duration_ms,
                        changed_files_count=changes.stats.files_changed,
                        chunk_count=len(chunk_set.chunks),
                        context_truncated=chunk_set.is_truncated,
                        used_llm=True,
                    )

                    return qa_note
        finally:
            self._tracer.flush()
