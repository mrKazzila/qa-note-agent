from __future__ import annotations

import re
from collections.abc import Generator, Iterator
from dataclasses import dataclass
from tempfile import SpooledTemporaryFile
from typing import Literal, Protocol

SplitReason = Literal["file", "hunk", "hard"]


@dataclass(frozen=True, slots=True)
class DiffChunk:
    """Single patch chunk."""

    content: str
    files: tuple[str, ...]
    split_reason: SplitReason


class _TextReader(Protocol):
    def read(self, size: int = -1, /) -> str: ...


class DiffChunker:
    """Split unified Git diff into file-aware chunks."""

    def split(
        self,
        *,
        patch: str,
        max_chunk_chars: int,
    ) -> tuple[DiffChunk, ...]:
        """Split an in-memory patch using the streaming implementation."""
        from io import StringIO
        from typing import cast

        return tuple(
            self.iter_chunks(
                stream=cast(_TextReader, StringIO(patch)),
                max_chunk_chars=max_chunk_chars,
            ),
        )

    def iter_chunks(
        self,
        *,
        stream: _TextReader,
        max_chunk_chars: int,
    ) -> Iterator[DiffChunk]:
        """Yield chunks while keeping patch buffers bounded by the budget."""
        if max_chunk_chars <= 0:
            msg = "max_chunk_chars must be greater than 0"
            raise ValueError(msg)

        buffered_file_patches: list[tuple[str, str]] = []
        buffered_chars = 0

        file_patches = _iter_file_patch_spools(
            stream=stream,
            spool_memory_chars=max_chunk_chars,
        )
        try:
            for (
                file_patch,
                file_path,
                char_count,
                is_whitespace,
            ) in file_patches:
                try:
                    if is_whitespace:
                        continue

                    if char_count > max_chunk_chars:
                        if buffered_file_patches:
                            yield _combine_file_patches(
                                file_patches=buffered_file_patches,
                            )
                            buffered_file_patches = []
                            buffered_chars = 0

                        yield from _split_large_file_spool(
                            file_patch=file_patch,
                            file_path=file_path,
                            max_chunk_chars=max_chunk_chars,
                        )
                        continue

                    file_patch.seek(0)
                    normalized_patch = file_patch.read().rstrip()
                    candidate_chars = (
                        buffered_chars
                        + (1 if buffered_file_patches else 0)
                        + len(normalized_patch)
                    )

                    if (
                        buffered_file_patches
                        and candidate_chars > max_chunk_chars
                    ):
                        yield _combine_file_patches(
                            file_patches=buffered_file_patches,
                        )
                        buffered_file_patches = []
                        buffered_chars = 0

                    buffered_file_patches.append(
                        (normalized_patch, file_path),
                    )
                    buffered_chars += len(normalized_patch)
                    if len(buffered_file_patches) > 1:
                        buffered_chars += 1
                finally:
                    file_patch.close()
        finally:
            file_patches.close()

        if buffered_file_patches:
            yield _combine_file_patches(file_patches=buffered_file_patches)


def _combine_file_patches(
    *,
    file_patches: list[tuple[str, str]],
) -> DiffChunk:
    return DiffChunk(
        content="\n".join(file_patch for file_patch, _ in file_patches),
        files=tuple(file_path for _, file_path in file_patches),
        split_reason="file",
    )


def _extract_file_path(*, first_line: str) -> str:
    match = re.match(r"^diff --git a/(.+?) b/(.+)$", first_line)

    if match is None:
        return "unknown"

    return match.group(2)


def _iter_file_patch_spools(
    *,
    stream: _TextReader,
    spool_memory_chars: int,
) -> Generator[tuple[SpooledTemporaryFile[str], str, int, bool]]:
    marker = "diff --git "
    current = _new_text_spool(max_memory_chars=spool_memory_chars)
    char_count = 0
    is_whitespace = True
    pending = ""
    previous_char: str | None = None

    try:
        while block := stream.read(64 * 1024):
            data = pending + block
            cursor = 0
            search_pos = 0
            last_complete_start = len(data) - len(marker)

            while search_pos <= last_complete_start:
                index = data.find(marker, search_pos)
                if index < 0 or index > last_complete_start:
                    break

                at_line_start = (
                    (previous_char == "\n")
                    if index == 0
                    else data[index - 1] == "\n"
                )
                if not at_line_start:
                    search_pos = index + 1
                    continue

                preceding = data[cursor:index]
                current.write(preceding)
                char_count += len(preceding)
                is_whitespace = is_whitespace and not preceding.strip()

                if char_count:
                    current.seek(0)
                    yield (
                        current,
                        _file_path_from_spool(current),
                        char_count,
                        is_whitespace,
                    )
                else:
                    current.close()

                current = _new_text_spool(
                    max_memory_chars=spool_memory_chars,
                )
                char_count = len(marker)
                is_whitespace = False
                current.write(marker)
                cursor = index + len(marker)
                search_pos = cursor

            safe_end = max(
                cursor,
                len(data) - (len(marker) - 1),
            )
            remaining = data[cursor:safe_end]
            current.write(remaining)
            char_count += len(remaining)
            is_whitespace = is_whitespace and not remaining.strip()
            if safe_end:
                previous_char = data[safe_end - 1]
            pending = data[safe_end:]

        if pending:
            current.write(pending)
            char_count += len(pending)
            is_whitespace = is_whitespace and not pending.strip()

        if char_count:
            current.seek(0)
            yield (
                current,
                _file_path_from_spool(current),
                char_count,
                is_whitespace,
            )
            current = _new_text_spool(
                max_memory_chars=spool_memory_chars,
            )
    finally:
        current.close()


def _file_path_from_spool(
    file_patch: SpooledTemporaryFile[str],
) -> str:
    file_patch.seek(0)
    first_line = file_patch.readline(16 * 1024).rstrip("\r\n")
    file_patch.seek(0)
    return _extract_file_path(first_line=first_line)


def _new_text_spool(
    *,
    max_memory_chars: int,
) -> SpooledTemporaryFile[str]:
    return SpooledTemporaryFile(
        max_size=max_memory_chars,
        mode="w+t",
        encoding="utf-8",
        newline="",
    )


def _split_large_file_spool(
    *,
    file_patch: SpooledTemporaryFile[str],
    file_path: str,
    max_chunk_chars: int,
) -> Iterator[DiffChunk]:
    spool_memory_chars = max_chunk_chars
    header = _new_text_spool(max_memory_chars=spool_memory_chars)
    header_chars = 0
    hunk: SpooledTemporaryFile[str] | None = None
    hunk_chars = 0
    found_hunk = False
    current_content = ""
    current_has_hunks = False

    def finish_hunk() -> Iterator[DiffChunk]:
        nonlocal current_content, current_has_hunks
        assert hunk is not None
        header.seek(0)
        header_content = header.read()
        base_content = (
            current_content if current_has_hunks else header_content
        )

        if header_chars + hunk_chars <= max_chunk_chars:
            hunk.seek(0)
            hunk_content = hunk.read()
            if len(base_content) + hunk_chars <= max_chunk_chars:
                current_content = base_content + hunk_content
                current_has_hunks = True
                return

            if current_has_hunks:
                yield DiffChunk(
                    content=current_content,
                    files=(file_path,),
                    split_reason="hunk",
                )
            current_content = header_content + hunk_content
            current_has_hunks = True
            return

        if current_has_hunks:
            yield DiffChunk(
                content=current_content,
                files=(file_path,),
                split_reason="hunk",
            )

        yield from _hard_split_spool_parts(
            parts=(header_content, hunk),
            file_path=file_path,
            max_chunk_chars=max_chunk_chars,
        )
        current_content = header_content
        current_has_hunks = False

    try:
        file_patch.seek(0)
        at_line_start = True
        while line_part := file_patch.readline(64 * 1024):
            starts_hunk = at_line_start and line_part.startswith("@@")
            at_line_start = line_part.endswith("\n")

            if starts_hunk:
                if not found_hunk and header_chars > max_chunk_chars:
                    file_patch.seek(0)
                    yield from _hard_split_spool(
                        text=file_patch,
                        file_path=file_path,
                        max_chunk_chars=max_chunk_chars,
                    )
                    return

                found_hunk = True
                if hunk is not None:
                    yield from finish_hunk()
                    hunk.close()
                hunk = _new_text_spool(
                    max_memory_chars=spool_memory_chars,
                )
                hunk_chars = 0

            if hunk is None:
                header.write(line_part)
                header_chars += len(line_part)
            else:
                hunk.write(line_part)
                hunk_chars += len(line_part)

        if not found_hunk:
            file_patch.seek(0)
            yield from _hard_split_spool(
                text=file_patch,
                file_path=file_path,
                max_chunk_chars=max_chunk_chars,
            )
            return

        if hunk is not None:
            yield from finish_hunk()

        if current_has_hunks:
            yield DiffChunk(
                content=current_content,
                files=(file_path,),
                split_reason="hunk",
            )
    finally:
        header.close()
        if hunk is not None:
            hunk.close()


def _hard_split_spool(
    *,
    text: SpooledTemporaryFile[str],
    file_path: str,
    max_chunk_chars: int,
) -> Iterator[DiffChunk]:
    yield from _hard_split_spool_parts(
        parts=(text,),
        file_path=file_path,
        max_chunk_chars=max_chunk_chars,
    )


def _hard_split_spool_parts(
    *,
    parts: tuple[str | SpooledTemporaryFile[str], ...],
    file_path: str,
    max_chunk_chars: int,
) -> Iterator[DiffChunk]:
    marker = (
        f"# NOTE: this diff chunk was split inside a large hunk "
        f"for `{file_path}`.\n"
    )
    available_chars = max_chunk_chars - len(marker)

    if available_chars <= 0:
        marker = ""
        available_chars = max_chunk_chars

    segment = ""
    for part in parts:
        if isinstance(part, str):
            pieces = (part,)
        else:
            part.seek(0)
            pieces = iter(lambda: part.read(64 * 1024), "")

        for piece in pieces:
            offset = 0
            while offset < len(piece):
                available = available_chars - len(segment)
                segment += piece[offset : offset + available]
                offset += available
                if len(segment) == available_chars:
                    yield DiffChunk(
                        content=marker + segment,
                        files=(file_path,),
                        split_reason="hard",
                    )
                    segment = ""

    if segment:
        yield DiffChunk(
            content=marker + segment,
            files=(file_path,),
            split_reason="hard",
        )
