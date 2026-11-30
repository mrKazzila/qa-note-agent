from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import perf_counter
from typing import cast

import structlog

from qa_note_agent.application.policies.diff_exclusions import (
    DEFAULT_DIFF_EXCLUDE_PATTERNS,
)
from qa_note_agent.application.ports.git import GitClient, TextReader
from qa_note_agent.domain.branch_changes import BranchChanges
from qa_note_agent.infrastructure.git.errors import GitCommandError
from qa_note_agent.infrastructure.git.parsers import (
    parse_changed_files,
    parse_commits,
    parse_numstat_summary,
)

logger = structlog.get_logger(__name__)


class CliGitClient(GitClient):
    """Git client implementation based on local git CLI."""

    def __init__(
        self,
        patch_exclude_patterns: tuple[
            str,
            ...,
        ] = DEFAULT_DIFF_EXCLUDE_PATTERNS,
    ) -> None:
        self._patch_exclude_patterns = patch_exclude_patterns

    @contextmanager
    def stream_branch_changes(
        self,
        repo_path: Path,
        base_ref: str,
        head_ref: str = "HEAD",
    ) -> Iterator[tuple[BranchChanges, TextReader]]:
        """Yield metadata and stream the patch directly from Git."""
        started_at = perf_counter()
        merge_base = self._merge_base(
            repo_path=repo_path,
            base_ref=base_ref,
            head_ref=head_ref,
        )
        changes = self._build_branch_changes_metadata(
            repo_path=repo_path,
            base_ref=base_ref,
            head_ref=head_ref,
            merge_base=merge_base,
        )
        git_args = (
            "diff",
            "--no-color",
            "--no-ext-diff",
            "--find-renames",
            f"{merge_base}...{head_ref}",
            "--",
            ".",
            *self._build_exclude_pathspecs(self._patch_exclude_patterns),
        )

        with tempfile.TemporaryFile(mode="w+b") as stderr_file:
            process = subprocess.Popen(
                ["git", *git_args],
                cwd=repo_path,
                stdout=subprocess.PIPE,
                stderr=stderr_file,
                text=True,
            )
            assert process.stdout is not None
            try:
                yield changes, cast(TextReader, process.stdout)
                process.stdout.close()
                returncode = process.wait()
                if returncode != 0:
                    stderr_file.seek(0)
                    stderr = stderr_file.read().decode(
                        "utf-8",
                        errors="replace",
                    ).strip()
                    logger.error(
                        "git_command_failed",
                        repo_path=str(repo_path),
                        git_args=git_args,
                        returncode=returncode,
                        stderr=stderr,
                    )
                    raise GitCommandError(
                        command=("git", *git_args),
                        stderr=stderr,
                        returncode=returncode,
                    )
                logger.info(
                    "git_branch_streamed",
                    repo_path=str(repo_path),
                    base_ref=base_ref,
                    head_ref=head_ref,
                    merge_base=merge_base,
                    changed_files_count=changes.stats.files_changed,
                    duration_ms=round((perf_counter() - started_at) * 1000),
                )
            except BaseException:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                raise
            finally:
                if not process.stdout.closed:
                    process.stdout.close()

    def analyze_branch(
        self,
        repo_path: Path,
        base_ref: str,
        head_ref: str = "HEAD",
    ) -> BranchChanges:
        started_at = perf_counter()

        merge_base = self._merge_base(
            repo_path=repo_path,
            base_ref=base_ref,
            head_ref=head_ref,
        )

        commits_raw = self._run_git(
            repo_path,
            "log",
            "--no-color",
            "--date=iso-strict",
            "--format=%H%x1f%an%x1f%ae%x1f%ad%x1f%s%x1f%b%x1e",
            f"{merge_base}..{head_ref}",
        )

        name_status_raw = self._run_git(
            repo_path,
            "diff",
            "--no-color",
            "--no-ext-diff",
            "--name-status",
            "-M",
            f"{merge_base}...{head_ref}",
        )

        numstat_raw = self._run_git(
            repo_path,
            "diff",
            "--no-color",
            "--no-ext-diff",
            "--numstat",
            "-M",
            f"{merge_base}...{head_ref}",
        )

        stat_raw = self._run_git(
            repo_path,
            "diff",
            "--no-color",
            "--no-ext-diff",
            "--stat",
            f"{merge_base}...{head_ref}",
        )

        patch = self._run_git(
            repo_path,
            "diff",
            "--no-color",
            "--no-ext-diff",
            "--find-renames",
            f"{merge_base}...{head_ref}",
            "--",
            ".",
            *self._build_exclude_pathspecs(self._patch_exclude_patterns),
        )

        changes = BranchChanges(
            base_ref=base_ref,
            head_ref=head_ref,
            merge_base=merge_base,
            commits=parse_commits(commits_raw),
            changed_files=parse_changed_files(name_status_raw),
            stats=parse_numstat_summary(numstat_raw),
            stat_raw=stat_raw,
            patch=patch,
        )

        logger.info(
            "git_branch_analyzed",
            repo_path=str(repo_path),
            base_ref=base_ref,
            head_ref=head_ref,
            merge_base=merge_base,
            commit_count=len(changes.commits),
            changed_files_count=changes.stats.files_changed,
            insertions=changes.stats.insertions,
            deletions=changes.stats.deletions,
            binary_files=changes.stats.binary_files,
            patch_size_bytes=len(changes.patch.encode("utf-8")),
            patch_exclude_patterns_count=len(self._patch_exclude_patterns),
            duration_ms=round((perf_counter() - started_at) * 1000),
        )

        return changes

    def _merge_base(
        self,
        repo_path: Path,
        base_ref: str,
        head_ref: str,
    ) -> str:
        return self._run_git(
            repo_path,
            "merge-base",
            base_ref,
            head_ref,
        ).strip()

    def _build_branch_changes_metadata(
        self,
        *,
        repo_path: Path,
        base_ref: str,
        head_ref: str,
        merge_base: str,
    ) -> BranchChanges:
        commits_raw = self._run_git(
            repo_path,
            "log",
            "--no-color",
            "--date=iso-strict",
            "--format=%H%x1f%an%x1f%ae%x1f%ad%x1f%s%x1f%b%x1e",
            f"{merge_base}..{head_ref}",
        )
        name_status_raw = self._run_git(
            repo_path,
            "diff",
            "--no-color",
            "--no-ext-diff",
            "--name-status",
            "-M",
            f"{merge_base}...{head_ref}",
        )
        numstat_raw = self._run_git(
            repo_path,
            "diff",
            "--no-color",
            "--no-ext-diff",
            "--numstat",
            "-M",
            f"{merge_base}...{head_ref}",
        )
        stat_raw = self._run_git(
            repo_path,
            "diff",
            "--no-color",
            "--no-ext-diff",
            "--stat",
            f"{merge_base}...{head_ref}",
        )
        return BranchChanges(
            base_ref=base_ref,
            head_ref=head_ref,
            merge_base=merge_base,
            commits=parse_commits(commits_raw),
            changed_files=parse_changed_files(name_status_raw),
            stats=parse_numstat_summary(numstat_raw),
            stat_raw=stat_raw,
            patch="",
        )

    def _run_git(self, repo_path: Path, *args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=repo_path,
            text=True,
            capture_output=True,
            check=False,
        )

        if result.returncode != 0:
            logger.error(
                "git_command_failed",
                repo_path=str(repo_path),
                git_args=args,
                returncode=result.returncode,
                stderr=result.stderr.strip(),
            )
            raise GitCommandError(
                command=("git", *args),
                stderr=result.stderr.strip(),
                returncode=result.returncode,
            )

        return result.stdout

    @staticmethod
    def _build_exclude_pathspecs(patterns: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(f":(exclude,top,glob){pattern}" for pattern in patterns)
