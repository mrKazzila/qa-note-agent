from __future__ import annotations

import subprocess
from io import StringIO
from pathlib import Path

import pytest

from qa_note_agent.infrastructure.git.cli_git_client import CliGitClient
from qa_note_agent.infrastructure.git.errors import GitCommandError


def _run_git(repo_path: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", *args],
        cwd=repo_path,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_stream_branch_changes_reads_patch_from_real_git_process(
    tmp_path: Path,
) -> None:
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    _run_git(repo_path, "init", "-b", "main")
    _run_git(repo_path, "config", "user.name", "Test User")
    _run_git(repo_path, "config", "user.email", "test@example.com")
    _run_git(repo_path, "config", "commit.gpgsign", "false")
    changed_file = repo_path / "sample.txt"
    changed_file.write_text("before\n", encoding="utf-8")
    _run_git(repo_path, "add", "sample.txt")
    _run_git(repo_path, "commit", "-m", "test: base")
    _run_git(repo_path, "branch", "base")
    changed_file.write_text("after\n", encoding="utf-8")
    _run_git(repo_path, "add", "sample.txt")
    _run_git(repo_path, "commit", "-m", "test: change")

    client = CliGitClient(patch_exclude_patterns=())
    streamed_parts: list[str] = []
    with client.stream_branch_changes(
        repo_path=repo_path,
        base_ref="base",
    ) as (changes, patch_stream):
        while block := patch_stream.read(17):
            streamed_parts.append(block)

    analyzed_changes = client.analyze_branch(
        repo_path=repo_path,
        base_ref="base",
    )

    assert changes.stats.files_changed == 1
    assert changes.changed_files[0].path == "sample.txt"
    assert "diff --git a/sample.txt b/sample.txt" in "".join(streamed_parts)
    assert "".join(streamed_parts) == analyzed_changes.patch


def test_stream_branch_changes_raises_for_nonzero_diff_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FailingProcess:
        def __init__(self) -> None:
            self.stdout = StringIO("partial patch")
            self.returncode: int | None = None

        def poll(self) -> int | None:
            return self.returncode

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            self.returncode = 9
            return self.returncode

        def terminate(self) -> None:
            self.returncode = -15

        def kill(self) -> None:
            self.returncode = -9

    process = _FailingProcess()
    client = CliGitClient(patch_exclude_patterns=())
    monkeypatch.setattr(client, "_merge_base", lambda **_: "base")
    monkeypatch.setattr(client, "_run_git", lambda *_: "")
    monkeypatch.setattr(
        "qa_note_agent.infrastructure.git.cli_git_client.subprocess.Popen",
        lambda *_args, **_kwargs: process,
    )

    with pytest.raises(GitCommandError, match="exit code 9"):
        with client.stream_branch_changes(
            repo_path=Path.cwd(),
            base_ref="main",
        ) as (_, patch_stream):
            assert patch_stream.read() == "partial patch"

    assert process.stdout.closed


def test_stream_branch_changes_stops_git_when_consumer_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Process:
        def __init__(self) -> None:
            self.stdout = StringIO("partial patch")
            self.returncode: int | None = None
            self.was_terminated = False

        def poll(self) -> int | None:
            return self.returncode

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return self.returncode or 0

        def terminate(self) -> None:
            self.was_terminated = True
            self.returncode = -15

        def kill(self) -> None:
            self.returncode = -9

    process = _Process()
    client = CliGitClient(patch_exclude_patterns=())
    monkeypatch.setattr(client, "_merge_base", lambda **_: "base")
    monkeypatch.setattr(client, "_run_git", lambda *_: "")
    monkeypatch.setattr(
        "qa_note_agent.infrastructure.git.cli_git_client.subprocess.Popen",
        lambda *_args, **_kwargs: process,
    )

    with pytest.raises(RuntimeError, match="consumer failed"):
        with client.stream_branch_changes(
            repo_path=Path.cwd(),
            base_ref="main",
        ):
            raise RuntimeError("consumer failed")

    assert process.was_terminated
    assert process.stdout.closed
