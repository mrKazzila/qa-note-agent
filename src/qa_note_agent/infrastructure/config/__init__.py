from pathlib import Path

from qa_note_agent.infrastructure.config.settings import Settings

__all__ = ("Settings", "load_settings")


def load_settings(*, env_file: Path | str | None = None) -> Settings:
    """Load application settings from the configured sources."""
    return Settings(_env_file=env_file)  # ty: ignore[unknown-argument]
