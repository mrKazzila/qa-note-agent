from __future__ import annotations

from qa_note_agent.application.dtos.qa_note_generation import (
    QaNoteDraft,
    QaNoteDraftItem,
    VerifiedFinding,
)
from qa_note_agent.application.services.qa_note_renderer import (
    render_empty_changes_qa_note,
    render_qa_note_draft,
)


def test_render_draft_escapes_model_text_and_source_paths() -> None:
    marker = '<img src=x onerror="alert(1)"> ![link](https://evil.example)'
    draft = QaNoteDraft(
        summary=(QaNoteDraftItem(text=marker, finding_ids=("F1-1",)),),
        what_changed=(),
        what_to_test=(),
        regression_risks=(),
        edge_cases=(),
        notes=(),
    )
    finding = VerifiedFinding(
        id="F1-1",
        category="change",
        text="verified",
        source_path=marker,
        chunk_index=1,
    )

    rendered = render_qa_note_draft(
        draft=draft,
        findings=(finding,),
        was_context_truncated=True,
    )

    assert "# For QA" in rendered
    assert "**Draft**" in rendered
    assert "## Summary" in rendered
    assert "## What changed" in rendered
    assert "## What to test" in rendered
    assert "## Regression risks" in rendered
    assert "## Edge cases" in rendered
    assert "## Notes" in rendered
    assert "Git context was truncated" in rendered
    assert "&lt;img" in rendered
    summary_line = next(
        line for line in rendered.splitlines() if line.startswith("- ")
    )
    source_line = next(
        line
        for line in rendered.splitlines()
        if line.startswith("  - Sources:")
    )
    assert "<img" not in summary_line
    assert r"!\[link](" in summary_line
    assert "![link](" not in summary_line
    assert source_line.startswith("  - Sources: `")
    assert source_line.endswith("`")


def test_render_draft_preserves_inline_code_and_source_path_literals() -> None:
    draft = QaNoteDraft(
        summary=(
            QaNoteDraftItem(
                text=(
                    "Verify `DiffChunker` when `max_chunk_chars` is set."
                ),
                finding_ids=("F1-1",),
            ),
        ),
        what_changed=(),
        what_to_test=(),
        regression_risks=(),
        edge_cases=(),
        notes=(),
    )
    finding = VerifiedFinding(
        id="F1-1",
        category="test",
        text="verified",
        source_path=(
            "tests/unit/presentation/cli/test_qa_note_context_chunks.py"
        ),
        chunk_index=1,
    )

    rendered = render_qa_note_draft(
        draft=draft,
        findings=(finding,),
        was_context_truncated=False,
    )

    assert "- Verify `DiffChunker` when `max_chunk_chars` is set." in rendered
    assert (
        "  - Sources: `tests/unit/presentation/cli/"
        "test_qa_note_context_chunks.py`"
    ) in rendered
    assert r"DiffChunker\`" not in rendered
    assert r"max\_chunk_chars" not in rendered
    assert r"test\_qa\_note\_context\_chunks" not in rendered


def test_render_empty_changes_keeps_sections_and_marks_draft() -> None:
    rendered = render_empty_changes_qa_note(
        base_ref="<script>alert(1)</script>",
        head_ref="feature",
    )

    assert "# For QA" in rendered
    assert "**Draft**" in rendered
    assert "## Summary" in rendered
    assert "## What changed" in rendered
    assert "## What to test" in rendered
    assert "## Regression risks" in rendered
    assert "## Edge cases" in rendered
    assert "## Notes" in rendered
    assert "<script>" not in rendered
