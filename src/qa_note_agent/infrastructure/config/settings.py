__all__ = ("Settings",)

from typing import Literal, final

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from qa_note_agent.infrastructure.config.app import AppSettings
from qa_note_agent.infrastructure.config.langfuse import LangfuseSettings
from qa_note_agent.infrastructure.config.llm import LlmSettings


@final
class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file_encoding="utf-8",
        env_prefix="QA_NOTE_AGENT_",
        env_nested_delimiter="__",
        dotenv_filtering="only_existing",
        extra="ignore",
    )

    environment: Literal["local", "test", "production"] = "production"

    app: AppSettings = Field(default_factory=AppSettings)
    langfuse: LangfuseSettings = Field(default_factory=LangfuseSettings)
    llm: LlmSettings = Field(default_factory=LlmSettings)

    @property
    def debug(self) -> bool:
        return self.app.debug
