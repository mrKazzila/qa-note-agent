__all__ = ("AppSettings",)

from importlib import metadata

from pydantic import BaseModel, Field

from qa_note_agent.infrastructure.config.logging import LoggingSettings


def _installed_package_version() -> str:
    try:
        return metadata.version("qa-note-agent")
    except metadata.PackageNotFoundError:
        return "0.0.0+unknown"


class AppSettings(BaseModel):
    """Application settings."""

    name: str = "qa_note_agent"
    version: str = Field(default_factory=_installed_package_version)
    debug: bool = False

    logging: LoggingSettings = Field(
        default_factory=lambda: LoggingSettings(renderer="console"),
    )
