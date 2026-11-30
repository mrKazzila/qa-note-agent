from __future__ import annotations

import pickle
import tempfile
from collections.abc import Iterator, Sequence
from typing import BinaryIO, overload

import structlog

from qa_note_agent.application.dtos.qa_note_context import (
    QaNoteContextChunk,
    QaNoteContextChunkSet,
)
from qa_note_agent.application.ports.git import TextReader
from qa_note_agent.application.services.diff_chunker import (
    DiffChunk,
    DiffChunker,
)
from qa_note_agent.application.services.qa_note_context_renderer import (
    build_chunk_title,
    render_chunk_content,
    render_no_patch_chunk_content,
    render_shared_context,
)
from qa_note_agent.domain.branch_changes import BranchChanges

logger = structlog.get_logger(__name__)


class BuildQaNoteContextChunksUseCase:
    """Build chunked LLM-ready context from Git branch changes."""

    def __init__(self, diff_chunker: DiffChunker) -> None:
        self._diff_chunker = diff_chunker

    def execute(
        self,
        *,
        changes: BranchChanges,
        max_chunk_chars: int = 12_000,
        max_changed_files: int = 80,
        max_commits: int = 30,
    ) -> QaNoteContextChunkSet:
        if max_chunk_chars < 2_000:
            msg = "max_chunk_chars must be at least 2000"
            raise ValueError(msg)

        context = render_shared_context(
            changes=changes,
            max_changed_files=max_changed_files,
            max_commits=max_commits,
        )
        shared_context = context.content
        is_shared_context_truncated = context.is_truncated

        patch_budget = max(1_000, max_chunk_chars - len(shared_context) - 800)

        diff_chunks = self._diff_chunker.split(
            patch=changes.patch,
            max_chunk_chars=patch_budget,
        )

        if not diff_chunks:
            logger.info(
                "qa_note_context_chunked",
                chunk_count=1,
                max_chunk_chars=max_chunk_chars,
                patch_budget=patch_budget,
                changed_files_count=changes.stats.files_changed,
                commit_count=len(changes.commits),
                shared_context_truncated=is_shared_context_truncated,
                patch_present=False,
            )
            chunk = QaNoteContextChunk(
                index=1,
                total=1,
                title="No patch",
                content=render_no_patch_chunk_content(
                    shared_context=shared_context,
                ),
                files=(),
                is_truncated=is_shared_context_truncated,
            )

            return QaNoteContextChunkSet(
                chunks=(chunk,),
                is_truncated=is_shared_context_truncated,
            )

        total = len(diff_chunks)
        chunks: list[QaNoteContextChunk] = []

        for index, diff_chunk in enumerate(diff_chunks, start=1):
            title = build_chunk_title(files=diff_chunk.files)

            chunks.append(
                QaNoteContextChunk(
                    index=index,
                    total=total,
                    title=title,
                    content=render_chunk_content(
                        index=index,
                        total=total,
                        title=title,
                        shared_context=shared_context,
                        patch=diff_chunk.content,
                        files=diff_chunk.files,
                        split_reason=diff_chunk.split_reason,
                    ),
                    files=diff_chunk.files,
                    is_truncated=is_shared_context_truncated,
                ),
            )

        logger.info(
            "qa_note_context_chunked",
            chunk_count=total,
            max_chunk_chars=max_chunk_chars,
            patch_budget=patch_budget,
            changed_files_count=changes.stats.files_changed,
            commit_count=len(changes.commits),
            shared_context_truncated=is_shared_context_truncated,
            patch_present=True,
        )

        return QaNoteContextChunkSet(
            chunks=tuple(chunks),
            is_truncated=is_shared_context_truncated,
        )

    def execute_stream(
        self,
        *,
        changes: BranchChanges,
        patch_stream: TextReader,
        max_chunk_chars: int = 12_000,
        max_changed_files: int = 80,
        max_commits: int = 30,
    ) -> QaNoteContextChunkSet:
        if max_chunk_chars < 2_000:
            msg = "max_chunk_chars must be at least 2000"
            raise ValueError(msg)

        context = render_shared_context(
            changes=changes,
            max_changed_files=max_changed_files,
            max_commits=max_commits,
        )
        shared_context = context.content
        is_shared_context_truncated = context.is_truncated
        patch_budget = max(1_000, max_chunk_chars - len(shared_context) - 800)
        chunk_file = tempfile.TemporaryFile(mode="w+b")
        chunk_count = 0

        try:
            for diff_chunk in self._diff_chunker.iter_chunks(
                stream=patch_stream,
                max_chunk_chars=patch_budget,
            ):
                pickle.dump(
                    diff_chunk,
                    chunk_file,
                    protocol=pickle.HIGHEST_PROTOCOL,
                )
                chunk_count += 1

            if not chunk_count:
                chunk_file.close()
                logger.info(
                    "qa_note_context_chunked",
                    chunk_count=1,
                    max_chunk_chars=max_chunk_chars,
                    patch_budget=patch_budget,
                    changed_files_count=changes.stats.files_changed,
                    commit_count=len(changes.commits),
                    shared_context_truncated=is_shared_context_truncated,
                    patch_present=False,
                )
                chunk = QaNoteContextChunk(
                    index=1,
                    total=1,
                    title="No patch",
                    content=render_no_patch_chunk_content(
                        shared_context=shared_context,
                    ),
                    files=(),
                    is_truncated=is_shared_context_truncated,
                )
                return QaNoteContextChunkSet(
                    chunks=(chunk,),
                    is_truncated=is_shared_context_truncated,
                )

            logger.info(
                "qa_note_context_chunked",
                chunk_count=chunk_count,
                max_chunk_chars=max_chunk_chars,
                patch_budget=patch_budget,
                changed_files_count=changes.stats.files_changed,
                commit_count=len(changes.commits),
                shared_context_truncated=is_shared_context_truncated,
                patch_present=True,
            )
            chunks = _SpoolContextChunks(
                chunk_file=chunk_file,
                total=chunk_count,
                shared_context=shared_context,
                is_truncated=is_shared_context_truncated,
            )
            return QaNoteContextChunkSet(
                chunks=chunks,
                is_truncated=is_shared_context_truncated,
            )
        except BaseException:
            chunk_file.close()
            raise


class _SpoolContextChunks(Sequence[QaNoteContextChunk]):
    def __init__(
        self,
        *,
        chunk_file: BinaryIO,
        total: int,
        shared_context: str,
        is_truncated: bool,
    ) -> None:
        self._chunk_file = chunk_file
        self._total = total
        self._shared_context = shared_context
        self._is_truncated = is_truncated

    def __len__(self) -> int:
        return self._total

    def __iter__(self) -> Iterator[QaNoteContextChunk]:
        self._chunk_file.seek(0)
        for index in range(1, self._total + 1):
            diff_chunk: DiffChunk = pickle.load(self._chunk_file)
            title = build_chunk_title(files=diff_chunk.files)
            yield QaNoteContextChunk(
                index=index,
                total=self._total,
                title=title,
                content=render_chunk_content(
                    index=index,
                    total=self._total,
                    title=title,
                    shared_context=self._shared_context,
                    patch=diff_chunk.content,
                    files=diff_chunk.files,
                    split_reason=diff_chunk.split_reason,
                ),
                files=diff_chunk.files,
                is_truncated=self._is_truncated,
            )

    @overload
    def __getitem__(self, index: int) -> QaNoteContextChunk: ...

    @overload
    def __getitem__(self, index: slice) -> tuple[QaNoteContextChunk, ...]: ...

    def __getitem__(
        self,
        index: int | slice,
    ) -> QaNoteContextChunk | tuple[QaNoteContextChunk, ...]:
        if isinstance(index, slice):
            return tuple(self)[index]

        resolved_index = index if index >= 0 else self._total + index
        if resolved_index < 0 or resolved_index >= self._total:
            raise IndexError(index)
        return next(
            chunk
            for chunk in self
            if chunk.index == resolved_index + 1
        )

    def close(self) -> None:
        self._chunk_file.close()
