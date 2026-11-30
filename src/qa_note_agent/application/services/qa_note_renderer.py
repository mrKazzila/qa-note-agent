from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from qa_note_agent.application.dtos.qa_note_generation import (
    QaNoteDraft,
    QaNoteDraftItem,
    VerifiedFinding,
)

_SAFE_INLINE_CODE_SPAN = re.compile(
    r"(?<!`)`([A-Za-z0-9][A-Za-z0-9_./:-]{0,119})`(?!`)",
)
_AUTOLINK = re.compile(
    r"(?i)(?<![\w])(?:https?://[^\s<>]+|www\.[^\s<>]+|"
    r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,})",
)


def render_qa_note_draft(
    *,
    draft: QaNoteDraft,
    findings: Sequence[VerifiedFinding],
    was_context_truncated: bool,
) -> str:
    findings_by_id = {finding.id: finding for finding in findings}
    lines = [
        "# For QA",
        "",
        "> **Draft** — review against the diff before use.",
        "",
    ]

    if was_context_truncated:
        lines.extend(
            (
                "> Warning: Git context was truncated; this draft may be "
                "incomplete.",
                "",
            ),
        )

    sections = (
        ("Summary", draft.summary),
        ("What changed", draft.what_changed),
        ("What to test", draft.what_to_test),
        ("Regression risks", draft.regression_risks),
        ("Edge cases", draft.edge_cases),
        ("Notes", draft.notes),
    )
    for title, items in sections:
        lines.extend(
            _render_section(
                title=title,
                items=items,
                findings_by_id=findings_by_id,
            ),
        )

    return "\n".join(lines).rstrip()


def render_empty_changes_qa_note(*, base_ref: str, head_ref: str) -> str:
    return "\n".join(
        (
            "# For QA",
            "",
            "> **Draft** — review against the diff before use.",
            "",
            "## Summary",
            (
                "- No Git changes were detected between "
                f"{escape_qa_note_text(base_ref)} and "
                f"{escape_qa_note_text(head_ref)}."
            ),
            "",
            "## What changed",
            "- No changed files were found.",
            "",
            "## What to test",
            "- No QA checks are required for this diff.",
            "",
            "## Regression risks",
            ("- No regression risks were detected because the diff is empty."),
            "",
            "## Edge cases",
            ("- Verify the selected base ref if changes were expected."),
            "",
            "## Notes",
            (
                "- Run with another `--base` value if this branch should "
                "contain changes."
            ),
        ),
    )


def escape_qa_note_text(value: str) -> str:
    value = _replace_control_characters(value)
    escaped: list[str] = []
    position = 0
    for match in _SAFE_INLINE_CODE_SPAN.finditer(value):
        escaped.extend(_escape_plain_text(value[position : match.start()]))
        escaped.append(match.group())
        position = match.end()

    escaped.extend(_escape_plain_text(value[position:]))
    return "".join(escaped)


def _escape_plain_text(value: str) -> list[str]:
    escaped: list[str] = []
    position = 0
    for match in _AUTOLINK.finditer(value):
        escaped.extend(_escape_markdown_text(value[position : match.start()]))
        escaped.append(_render_literal(match.group()))
        position = match.end()

    escaped.extend(_escape_markdown_text(value[position:]))
    return escaped


def _escape_markdown_text(value: str) -> list[str]:
    escaped: list[str] = []
    for character in value:
        if character == "&":
            escaped.append("&amp;")
        elif character == "<":
            escaped.append("&lt;")
        elif character == ">":
            escaped.append("&gt;")
        elif character in ("[", "`", "\\"):
            escaped.append(f"\\{character}")
        else:
            escaped.append(character)

    return escaped


def _render_literal(value: str) -> str:
    value = _replace_control_characters(value)
    backtick_runs = re.findall(r"`+", value)
    delimiter = "`" * (max(map(len, backtick_runs), default=0) + 1)
    has_edge_space_or_backtick = (
        value.startswith((" ", "`"))
        or value.endswith((" ", "`"))
    )
    padding = " " if has_edge_space_or_backtick else ""
    return f"{delimiter}{padding}{value}{padding}{delimiter}"


def _replace_control_characters(value: str) -> str:
    return "".join(
        " " if unicodedata.category(character).startswith("C") else character
        for character in value
    )


def _render_section(
    *,
    title: str,
    items: Sequence[QaNoteDraftItem],
    findings_by_id: dict[str, VerifiedFinding],
) -> list[str]:
    lines = [f"## {title}", ""]
    if not items:
        lines.extend(("- No items generated.", ""))
        return lines

    for item in items:
        lines.append(f"- {escape_qa_note_text(item.text)}")
        source_paths = dict.fromkeys(
            findings_by_id[finding_id].source_path
            for finding_id in item.finding_ids
        )
        escaped_paths = ", ".join(
            _render_literal(source_path) for source_path in source_paths
        )
        lines.append(f"  - Sources: {escaped_paths}")

    lines.append("")
    return lines
