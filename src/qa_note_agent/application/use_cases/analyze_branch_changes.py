from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from io import StringIO
from pathlib import Path
from typing import cast

from qa_note_agent.application.ports.git import GitClient, TextReader
from qa_note_agent.domain.branch_changes import BranchChanges


class AnalyzeBranchChangesUseCase:
    def __init__(self, git_client: GitClient) -> None:
        self._git_client = git_client

    def execute(
        self,
        repo_path: Path,
        base_ref: str,
        head_ref: str = "HEAD",
    ) -> BranchChanges:
        return self._git_client.analyze_branch(
            repo_path=repo_path,
            base_ref=base_ref,
            head_ref=head_ref,
        )

    @contextmanager
    def stream(
        self,
        repo_path: Path,
        base_ref: str,
        head_ref: str = "HEAD",
    ) -> Iterator[tuple[BranchChanges, TextReader]]:
        stream_changes = getattr(
            getattr(self, "_git_client", None),
            "stream_branch_changes",
            None,
        )
        if stream_changes is None:
            changes = self.execute(
                repo_path=repo_path,
                base_ref=base_ref,
                head_ref=head_ref,
            )
            yield changes, cast(TextReader, StringIO(changes.patch))
            return

        with stream_changes(
            repo_path=repo_path,
            base_ref=base_ref,
            head_ref=head_ref,
        ) as result:
            yield result
