import json
from importlib import metadata
from pathlib import Path

import pytest

from qa_note_agent.infrastructure.config import (
    app as app_config,
    load_settings,
)
from qa_note_agent.infrastructure.config.app import AppSettings


def test_load_settings_reads_updated_environment_without_caching(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QA_NOTE_AGENT_APP__DEBUG", "false")
    first_settings = load_settings()

    monkeypatch.setenv("QA_NOTE_AGENT_APP__DEBUG", "true")
    second_settings = load_settings()

    assert first_settings.app.debug is False
    assert second_settings.app.debug is True
    assert first_settings is not second_settings


def test_load_settings_uses_environment_over_dotenv(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("QA_NOTE_AGENT_APP__DEBUG=false\n", encoding="utf-8")
    monkeypatch.setenv("QA_NOTE_AGENT_APP__DEBUG", "true")

    settings = load_settings(env_file=env_file)

    assert settings.app.debug is True


def test_load_settings_does_not_find_dotenv_implicitly(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    env_dir = tmp_path / "env"
    env_dir.mkdir()
    (env_dir / ".env").write_text(
        "QA_NOTE_AGENT_APP__DEBUG=true\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("QA_NOTE_AGENT_APP__DEBUG", raising=False)

    settings = load_settings()

    assert settings.app.debug is False


def test_load_settings_reads_documented_logging_environment_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QA_NOTE_AGENT_APP__LOGGING__LEVEL", "DEBUG")
    monkeypatch.setenv("QA_NOTE_AGENT_APP__LOGGING__RENDERER", "json")
    monkeypatch.setenv(
        "QA_NOTE_AGENT_APP__LOGGING__USE_UTC_TIMESTAMPS",
        "false",
    )

    settings = load_settings()

    assert settings.app.logging.level == "DEBUG"
    assert settings.app.logging.renderer == "json"
    assert settings.app.logging.use_utc_timestamps is False


def test_load_settings_ignores_compose_and_unknown_dotenv_keys(
    tmp_path: Path,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "QA_NOTE_AGENT_APP__DEBUG=true\n"
        "QA_NOTE_AGENT_EXTRA__TOKEN=extra-marker\n"
        "POSTGRES_PASSWORD=compose-marker\n",
        encoding="utf-8",
    )

    settings = load_settings(env_file=env_file)
    serialized = json.dumps(settings.model_dump(), default=str)

    assert settings.app.debug is True
    assert "extra-marker" not in serialized
    assert "compose-marker" not in serialized
    assert set(settings.model_dump()) == {
        "environment",
        "app",
        "langfuse",
        "llm",
    }


def test_langfuse_secret_is_masked_in_settings_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "langfuse-secret-marker"
    monkeypatch.setenv("QA_NOTE_AGENT_LANGFUSE__SECRET_KEY", secret)

    settings = load_settings()

    assert secret not in repr(settings)
    assert secret not in settings.model_dump_json()


def test_app_version_uses_installed_package_metadata() -> None:
    assert AppSettings().version == metadata.version("qa-note-agent")


def test_app_version_has_source_tree_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing_distribution(_: str) -> str:
        raise metadata.PackageNotFoundError

    monkeypatch.setattr(app_config.metadata, "version", missing_distribution)

    assert AppSettings().version == "0.0.0+unknown"


def test_app_version_can_be_overridden_by_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QA_NOTE_AGENT_APP__VERSION", "9.8.7")

    assert load_settings().app.version == "9.8.7"
