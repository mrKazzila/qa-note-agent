from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from qa_note_agent.application.dtos.llm import (
    LlmGenerateRequest,
    LlmGenerateResponse,
)
from qa_note_agent.application.errors import QaNoteGuardrailError
from qa_note_agent.application.services.diff_chunker import DiffChunker
from qa_note_agent.application.services.guarded_qa_llm import GuardedQaLlm
from qa_note_agent.application.services.qa_note_generator import (
    QaNoteGenerator,
)
from qa_note_agent.application.use_cases.analyze_branch_changes import (
    AnalyzeBranchChangesUseCase,
)
from qa_note_agent.application.use_cases.build_qa_note_context import (
    BuildQaNoteContextUseCase,
)
from qa_note_agent.application.use_cases.build_qa_note_context_chunks import (
    BuildQaNoteContextChunksUseCase,
)
from qa_note_agent.application.use_cases.generate_qa_note import (
    GenerateQaNoteUseCase,
)
from qa_note_agent.domain.branch_changes import (
    BranchChanges,
    ChangedFile,
    ChangeStats,
)
from qa_note_agent.presentation.cli.app import create_app
from qa_note_agent.presentation.cli.dependencies import CliContext


class _FixedAnalyzeBranchChangesUseCase(AnalyzeBranchChangesUseCase):
    def __init__(self, changes: BranchChanges) -> None:
        self._changes = changes

    def execute(
        self,
        repo_path: Path,
        base_ref: str,
        head_ref: str = "HEAD",
    ) -> BranchChanges:
        del repo_path, base_ref, head_ref
        return self._changes


class _RecordingLlmClient:
    def __init__(self) -> None:
        self.requests: list[LlmGenerateRequest] = []

    def generate(self, request: LlmGenerateRequest) -> LlmGenerateResponse:
        self.requests.append(request)
        prompt_data = json.loads(request.prompt)
        if isinstance(prompt_data, dict):
            return LlmGenerateResponse(text='{"findings":[]}')

        return LlmGenerateResponse(
            text=(
                '{"summary":[],"what_changed":[],"what_to_test":[],'
                '"regression_risks":[],"edge_cases":[],"notes":[]}'
            ),
        )


class _InvalidLlmClient:
    def generate(self, request: LlmGenerateRequest) -> LlmGenerateResponse:
        del request
        return LlmGenerateResponse(text="private-invalid-model-response")


def _create_app(
    changes: BranchChanges,
    llm_client: _RecordingLlmClient | _InvalidLlmClient,
):
    analyze_use_case = _FixedAnalyzeBranchChangesUseCase(changes)
    chunks_use_case = BuildQaNoteContextChunksUseCase(
        diff_chunker=DiffChunker(),
    )
    generate_use_case = GenerateQaNoteUseCase(
        analyze_branch_changes_use_case=analyze_use_case,
        build_qa_note_context_chunks_use_case=chunks_use_case,
        qa_note_generator=QaNoteGenerator(
            guarded_qa_llm=GuardedQaLlm(llm_client=llm_client),
        ),
    )
    context = CliContext(
        analyze_branch_changes_use_case=analyze_use_case,
        build_qa_note_context_use_case=BuildQaNoteContextUseCase(),
        build_qa_note_context_chunks_use_case=chunks_use_case,
        generate_qa_note_use_case=generate_use_case,
    )
    return create_app(name="qa_note_agent", version="0.0.1", context=context)


def _branch_changes(patch: str, *, files_changed: int = 1) -> BranchChanges:
    return BranchChanges(
        base_ref="main",
        head_ref="feature",
        merge_base="abc123",
        commits=(),
        changed_files=tuple(
            ChangedFile(path=f"src/file_{index}.py", status="M")
            for index in range(files_changed)
        ),
        stats=ChangeStats(
            files_changed=files_changed,
            insertions=1 if files_changed else 0,
            deletions=1 if files_changed else 0,
            binary_files=0,
        ),
        stat_raw=(
            "1 file changed, 1 insertion(+), 1 deletion(-)"
            if files_changed
            else "0 files changed"
        ),
        patch=patch,
    )


def test_chunk_commands_and_generate_use_packed_chunks() -> None:
    large_line = "x" * 1_400
    patch = f"""diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -1 +1 @@
-old
+new
diff --git a/tests/test_app.py b/tests/test_app.py
--- a/tests/test_app.py
+++ b/tests/test_app.py
@@ -1 +1 @@
-old_test
+new_test
diff --git a/src/large.py b/src/large.py
--- a/src/large.py
+++ b/src/large.py
@@ -1 +1 @@
-{large_line}
+{large_line}
diff --git a/src/last.py b/src/last.py
--- a/src/last.py
+++ b/src/last.py
@@ -1 +1 @@
-old
+new
diff --git a/tests/test_next.py b/tests/test_next.py
--- a/tests/test_next.py
+++ b/tests/test_next.py
@@ -1 +1 @@
-old_test
+new_test"""
    changes = BranchChanges(
        base_ref="main",
        head_ref="feature",
        merge_base="abc123",
        commits=(),
        changed_files=(
            ChangedFile(path="src/app.py", status="M"),
            ChangedFile(path="tests/test_app.py", status="M"),
            ChangedFile(path="src/large.py", status="M"),
            ChangedFile(path="src/last.py", status="M"),
            ChangedFile(path="tests/test_next.py", status="M"),
        ),
        stats=ChangeStats(
            files_changed=5,
            insertions=5,
            deletions=5,
            binary_files=0,
        ),
        stat_raw="5 files changed, 5 insertions(+), 5 deletions(-)",
        patch=patch,
    )
    analyze_use_case = _FixedAnalyzeBranchChangesUseCase(changes)
    chunks_use_case = BuildQaNoteContextChunksUseCase(
        diff_chunker=DiffChunker(),
    )
    llm_client = _RecordingLlmClient()
    generate_use_case = GenerateQaNoteUseCase(
        analyze_branch_changes_use_case=analyze_use_case,
        build_qa_note_context_chunks_use_case=chunks_use_case,
        qa_note_generator=QaNoteGenerator(
            guarded_qa_llm=GuardedQaLlm(llm_client=llm_client),
        ),
    )
    context = CliContext(
        analyze_branch_changes_use_case=analyze_use_case,
        build_qa_note_context_use_case=BuildQaNoteContextUseCase(),
        build_qa_note_context_chunks_use_case=chunks_use_case,
        generate_qa_note_use_case=generate_use_case,
    )
    app = create_app(name="qa_note_agent", version="0.0.1", context=context)
    runner = CliRunner()
    common_args = [
        "--repo",
        ".",
        "--base",
        "main",
        "--max-chunk-chars",
        "2000",
    ]
    expected_chunk_set = chunks_use_case.execute(
        changes=changes,
        max_chunk_chars=2_000,
    )
    individually_chunked_count = sum(
        len(
            chunks_use_case.execute(
                changes=replace(changes, patch=f"diff --git {file_patch}"),
                max_chunk_chars=2_000,
            ).chunks,
        )
        for file_patch in patch.split("diff --git ")[1:]
    )

    list_result = runner.invoke(
        app,
        ["build-context-chunks", *common_args, "--list"],
    )
    chunk_results = [
        runner.invoke(
            app,
            ["build-context-chunks", *common_args, "--chunk", str(index)],
        )
        for index in range(1, len(expected_chunk_set.chunks) + 1)
    ]
    generate_result = runner.invoke(app, ["generate", *common_args])

    assert list_result.exit_code == 0, list_result.output
    assert f"Chunks: {len(expected_chunk_set.chunks)}" in list_result.output
    assert individually_chunked_count == len(expected_chunk_set.chunks) + 2
    assert "src/app.py, tests/test_app.py" in list_result.output
    assert "src/last.py, tests/test_next.py" in list_result.output
    assert all(result.exit_code == 0 for result in chunk_results)
    rendered_chunks = "\n".join(result.output for result in chunk_results)
    assert "diff --git a/src/app.py b/src/app.py" in rendered_chunks
    assert "diff --git a/tests/test_app.py b/tests/test_app.py" in (
        rendered_chunks
    )
    assert "diff --git a/src/large.py b/src/large.py" in rendered_chunks
    assert "diff --git a/src/last.py b/src/last.py" in rendered_chunks
    assert "diff --git a/tests/test_next.py b/tests/test_next.py" in (
        rendered_chunks
    )
    assert large_line[:100] in rendered_chunks
    assert large_line[-100:] in rendered_chunks
    assert generate_result.exit_code == 0, generate_result.output
    assert len(llm_client.requests) == len(expected_chunk_set.chunks) + 1
    assert generate_result.stderr.splitlines() == [
        "Preparing Git diff and context chunks...",
        *(
            f"Analyzing chunk {index}/{len(expected_chunk_set.chunks)}..."
            for index in range(1, len(expected_chunk_set.chunks) + 1)
        ),
        (
            "Building final QA note "
            f"({len(expected_chunk_set.chunks) + 1}/"
            f"{len(expected_chunk_set.chunks) + 1})..."
        ),
    ]
    assert "# For QA" in generate_result.stdout
    assert "**Draft**" in generate_result.stdout
    assert generate_result.stdout.endswith(
        f"Chunks analyzed: {len(expected_chunk_set.chunks)}\n",
    )
    assert "Analyzing chunk" not in generate_result.stdout
    assert list_result.stderr.splitlines() == [
        "Preparing Git diff and context chunks...",
        f"Prepared {len(expected_chunk_set.chunks)} context chunks.",
    ]


def test_invalid_model_response_stops_before_final_stage() -> None:
    changes = _branch_changes(
        """diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -1 +1 @@
-old
+new""",
    )
    app = _create_app(changes, _InvalidLlmClient())
    runner = CliRunner()

    result = runner.invoke(
        app,
        ["generate", "--repo", ".", "--base", "main"],
    )

    assert result.exit_code != 0
    assert "Analyzing chunk 1/1..." in result.stderr
    assert "Building final QA note" not in result.stderr
    assert "private-invalid-model-response" not in result.output
    assert isinstance(result.exception, QaNoteGuardrailError)
    assert result.exception.code == "invalid_json"


def test_generate_does_not_report_llm_steps_when_diff_is_empty() -> None:
    llm_client = _RecordingLlmClient()
    app = _create_app(
        _branch_changes("", files_changed=0),
        llm_client,
    )
    runner = CliRunner()

    result = runner.invoke(
        app,
        ["generate", "--repo", ".", "--base", "main"],
    )

    assert result.exit_code == 0, result.output
    assert result.stderr.splitlines() == [
        "Preparing Git diff and context chunks...",
    ]
    assert llm_client.requests == []


@pytest.mark.parametrize("output_exists", [False, True])
def test_invalid_generation_does_not_create_or_overwrite_output(
    tmp_path: Path,
    output_exists: bool,
) -> None:
    patch = """diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -1 +1 @@
-old
+new"""
    app = _create_app(
        _branch_changes(patch),
        _InvalidLlmClient(),
    )
    output_path = tmp_path / "qa-note.md"
    if output_exists:
        output_path.write_text("existing note\n", encoding="utf-8")

    result = CliRunner().invoke(
        app,
        [
            "generate",
            "--repo",
            ".",
            "--base",
            "main",
            "--output",
            str(output_path),
        ],
    )

    assert result.exit_code != 0
    assert "private-invalid-model-response" not in result.output
    assert isinstance(result.exception, QaNoteGuardrailError)
    assert result.exception.code == "invalid_json"
    if output_exists:
        assert output_path.read_text(encoding="utf-8") == "existing note\n"
    else:
        assert not output_path.exists()


def test_truncation_warning_is_in_stdout_and_written_note(
    tmp_path: Path,
) -> None:
    patch = """diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -1 +1 @@
-old
+new"""
    changes = _branch_changes(patch, files_changed=81)
    runner = CliRunner()

    stdout_result = runner.invoke(
        _create_app(changes, _RecordingLlmClient()),
        ["generate", "--repo", ".", "--base", "main"],
    )
    output_path = tmp_path / "qa-note.md"
    file_result = runner.invoke(
        _create_app(changes, _RecordingLlmClient()),
        [
            "generate",
            "--repo",
            ".",
            "--base",
            "main",
            "--output",
            str(output_path),
        ],
    )

    assert stdout_result.exit_code == 0, stdout_result.output
    assert "Git context was truncated" in stdout_result.stdout
    assert "Context was truncated." not in stdout_result.stdout
    assert file_result.exit_code == 0, file_result.output
    assert "Context was truncated." in file_result.stdout
    assert "Git context was truncated" in output_path.read_text(
        encoding="utf-8",
    )
