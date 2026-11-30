from __future__ import annotations

import os
import socket
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest


def _run_git(repo_path: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", *args],
        cwd=repo_path,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def _create_repo_with_changes(repo_path: Path) -> None:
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


def _run_generate(
    repo_path: Path,
    *,
    debug: bool,
    base_url: str | None = None,
    output_path: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    if base_url is None:
        with socket.socket() as server_socket:
            server_socket.bind(("127.0.0.1", 0))
            port = server_socket.getsockname()[1]

        base_url = f"http://127.0.0.1:{port}"

    project_root = Path(__file__).resolve().parents[4]
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("QA_NOTE_AGENT_")
    }
    env.update(
        {
            "QA_NOTE_AGENT_ENVIRONMENT": "local",
            "PYTHONPATH": str(project_root / "src"),
            "QA_NOTE_AGENT_APP__DEBUG": str(debug).lower(),
            "QA_NOTE_AGENT_LLM__OLLAMA__BASE_URL": base_url,
            "QA_NOTE_AGENT_LLM__OLLAMA__TIMEOUT_SECONDS": "1",
        },
    )

    command = [
        sys.executable,
        "-m",
        "qa_note_agent.entrypoints.cli",
        "generate",
        "--repo",
        str(repo_path),
        "--base",
        "base",
    ]
    if output_path is not None:
        command.extend(("--output", str(output_path)))

    return subprocess.run(
        command,
        cwd=repo_path,
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
        env=env,
    )


def test_generate_shows_helpful_message_when_ollama_is_unavailable(
    tmp_path: Path,
) -> None:
    repo_path = tmp_path / "repo"
    _create_repo_with_changes(repo_path)

    result = _run_generate(repo_path, debug=False)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "Could not connect to Ollama" in result.stderr
    assert "ollama serve" in result.stderr
    assert "Traceback (most recent call last):" not in result.stderr


def test_generate_shows_traceback_when_debug_is_enabled(
    tmp_path: Path,
) -> None:
    repo_path = tmp_path / "repo"
    _create_repo_with_changes(repo_path)

    result = _run_generate(repo_path, debug=True)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "Traceback (most recent call last):" in result.stderr


def test_generate_hides_http_error_body_from_cli(
    tmp_path: Path,
) -> None:
    repo_path = tmp_path / "repo"
    _create_repo_with_changes(repo_path)
    marker = "private-http-error-marker"

    class _ErrorHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            response_body = f'{{"error":"{marker}"}}'.encode()
            self.send_response(500)
            self.send_header("Content-Length", str(len(response_body)))
            self.end_headers()
            self.wfile.write(response_body)

        def log_message(
            self,
            format: str,  # noqa: A002
            *args: object,
        ) -> None:
            del format, args

    server = ThreadingHTTPServer(("127.0.0.1", 0), _ErrorHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        result = _run_generate(
            repo_path,
            debug=False,
            base_url=f"http://127.0.0.1:{server.server_port}",
        )
    finally:
        server.shutdown()
        thread.join()
        server.server_close()

    assert result.returncode == 1
    assert result.stdout == ""
    assert "HTTP 500" in result.stderr
    assert marker not in result.stderr


@pytest.mark.parametrize("output_exists", [False, True])
def test_generate_rejects_invalid_model_response_without_touching_output(
    tmp_path: Path,
    output_exists: bool,
) -> None:
    repo_path = tmp_path / "repo"
    _create_repo_with_changes(repo_path)
    marker = "private-invalid-model-response"
    request_count = [0]

    class _InvalidResponseHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            request_count[0] += 1
            response_body = f'{{"response":"{marker}"}}'.encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(response_body)))
            self.end_headers()
            self.wfile.write(response_body)

        def log_message(
            self,
            format: str,  # noqa: A002
            *args: object,
        ) -> None:
            del format, args

    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        _InvalidResponseHandler,
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    output_path = tmp_path / "qa-note.md"
    if output_exists:
        output_path.write_text("existing note\n", encoding="utf-8")

    try:
        result = _run_generate(
            repo_path,
            debug=False,
            base_url=f"http://127.0.0.1:{server.server_port}",
            output_path=output_path,
        )
    finally:
        server.shutdown()
        thread.join()
        server.server_close()

    assert result.returncode == 1
    assert "Error:" in result.stderr
    assert "invalid_json" in result.stderr
    assert marker not in result.stdout + result.stderr
    assert request_count == [1]
    if output_exists:
        assert output_path.read_text(encoding="utf-8") == "existing note\n"
    else:
        assert not output_path.exists()
