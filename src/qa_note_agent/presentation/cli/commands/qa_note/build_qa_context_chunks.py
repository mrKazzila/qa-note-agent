from __future__ import annotations

import typer

from qa_note_agent.presentation.cli.commands.common.types import CLICommandFunc
from qa_note_agent.presentation.cli.commands.qa_note.options import (
    BuildQAContextChunkOptions as Options,
)
from qa_note_agent.presentation.cli.dependencies import CliContext
from qa_note_agent.presentation.cli.renderers.qa_note_context_chunks import (
    render_qa_note_context_chunk,
    render_qa_note_context_chunk_list,
)


def create_build_qa_context_chunks_command(
    context: CliContext,
) -> CLICommandFunc:
    """Create command for building chunked QA note LLM context."""

    def build_qa_context_chunks_command(
        repo_path: Options.repo_path.annotation = Options.repo_path.default,
        base_ref: Options.base_ref.annotation = Options.base_ref.default,
        head_ref: Options.head_ref.annotation = Options.head_ref.default,
        max_chunk_chars: Options.max_chunk_chars.annotation = (
            Options.max_chunk_chars.default
        ),
        chunk_index: Options.chunk_index.annotation = (
            Options.chunk_index.default
        ),
        list_only: Options.list_only.annotation = Options.list_only.default,
    ) -> None:
        """Build chunked LLM-ready context from local Git branch changes."""
        typer.echo(
            "Preparing Git diff and context chunks...",
            err=True,
        )
        chunk_set = None
        try:
            with context.analyze_branch_changes_use_case.stream(
                repo_path=repo_path,
                base_ref=base_ref,
                head_ref=head_ref,
            ) as (changes, patch_stream):
                chunk_set = (
                    context.build_qa_note_context_chunks_use_case
                    .execute_stream(
                        changes=changes,
                        patch_stream=patch_stream,
                        max_chunk_chars=max_chunk_chars,
                    )
                )
        except BaseException:
            if chunk_set is not None:
                chunk_set.close()
            raise

        assert chunk_set is not None

        with chunk_set:
            typer.echo(
                f"Prepared {len(chunk_set.chunks)} context chunks.",
                err=True,
            )
            if list_only:
                typer.echo(
                    render_qa_note_context_chunk_list(chunk_set=chunk_set),
                )
                return

            if chunk_index is not None:
                selected_chunk = next(
                    (
                        chunk
                        for chunk in chunk_set.chunks
                        if chunk.index == chunk_index
                    ),
                    None,
                )

                if selected_chunk is None:
                    msg = (
                        f"Chunk {chunk_index} does not exist. "
                        f"Available chunks: 1..{len(chunk_set.chunks)}"
                    )
                    raise typer.BadParameter(msg)

                typer.echo(
                    render_qa_note_context_chunk(chunk=selected_chunk),
                )
                return

            for index, chunk in enumerate(chunk_set.chunks):
                if index:
                    typer.echo("\n\n---\n\n", nl=False)
                typer.echo(chunk.content, nl=False)
            if chunk_set.is_truncated:
                typer.echo("\n\n> Context was truncated.", nl=False)
            typer.echo()

    return build_qa_context_chunks_command
