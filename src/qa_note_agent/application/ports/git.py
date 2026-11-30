from __future__ import annotations

from contextlib import AbstractContextManager
from pathlib import Path
from typing import Protocol

from qa_note_agent.domain.branch_changes import BranchChanges


class TextReader(Protocol):
    def read(self, size: int = -1, /) -> str: ...


class GitClient(Protocol):
    def analyze_branch(
        self,
        repo_path: Path,
        base_ref: str,
        head_ref: str = "HEAD",
    ) -> BranchChanges:
        """Analyze changes between base ref and head ref."""

    def stream_branch_changes(
        self,
        repo_path: Path,
        base_ref: str,
        head_ref: str = "HEAD",
    ) -> AbstractContextManager[tuple[BranchChanges, TextReader]]:
        """Return branch metadata and a context-managed patch stream."""
