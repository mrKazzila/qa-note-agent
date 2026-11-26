from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from typer.testing import CliRunner

from qa_note_agent.application.dtos.llm import (
    LlmGenerateRequest,
    LlmGenerateResponse,
)
from qa_note_agent.application.services.diff_chunker import DiffChunker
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
from qa_note_agent.config.settings.base import Settings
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
        return LlmGenerateResponse(text=f"response {len(self.requests)}")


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
        qa_note_generator=QaNoteGenerator(llm_client=llm_client),
    )
    context = CliContext(
        settings=Settings(environment="test"),
        analyze_branch_changes_use_case=analyze_use_case,
        build_qa_note_context_use_case=BuildQaNoteContextUseCase(),
        build_qa_note_context_chunks_use_case=chunks_use_case,
        generate_qa_note_use_case=generate_use_case,
    )
    app = create_app(context=context)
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
