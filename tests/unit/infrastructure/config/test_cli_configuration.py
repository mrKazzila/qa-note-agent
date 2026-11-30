import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("source", ["environment", "dotenv"])
def test_cli_reports_invalid_configuration_without_values_or_traceback(
    source: str,
    tmp_path: Path,
) -> None:
    invalid_value = "invalid-sample-rate-marker"
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("QA_NOTE_AGENT_")
    }
    if source == "environment":
        env["QA_NOTE_AGENT_LANGFUSE__SAMPLE_RATE"] = invalid_value
    else:
        env_dir = tmp_path / "env"
        env_dir.mkdir()
        (env_dir / ".env").write_text(
            f"QA_NOTE_AGENT_LANGFUSE__SAMPLE_RATE={invalid_value}\n",
            encoding="utf-8",
        )

    result = subprocess.run(
        [sys.executable, "-m", "qa_note_agent.entrypoints.cli", "--help"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        check=False,
        text=True,
    )
    output = result.stdout + result.stderr

    assert result.returncode != 0
    assert "QA_NOTE_AGENT_LANGFUSE__SAMPLE_RATE" in output
    assert invalid_value not in output
    assert "Traceback" not in output
