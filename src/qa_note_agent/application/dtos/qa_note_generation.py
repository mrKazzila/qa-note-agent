from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

FindingCategory = Literal["change", "risk", "test", "edge_case"]
FindingReferenceId = Annotated[
    str,
    Field(
        max_length=24,
        pattern=r"^F[1-9][0-9]*-[1-9][0-9]*$",
    ),
]


class _StrictResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ChunkFindingResponse(_StrictResponse):
    category: FindingCategory
    text: str = Field(min_length=1, max_length=1_200)
    source_path: str = Field(min_length=1, max_length=500)

    @field_validator("text", "source_path")
    @classmethod
    def reject_empty_or_control_text(cls, value: str) -> str:
        if not value.strip() or any(
            unicodedata.category(character).startswith("C")
            for character in value
        ):
            msg = "must be non-empty text without control characters"
            raise ValueError(msg)

        return value


class ChunkAnalysisResponse(_StrictResponse):
    findings: list[ChunkFindingResponse] = Field(max_length=20)


class QaNoteDraftItemResponse(_StrictResponse):
    text: str = Field(min_length=1, max_length=1_200)
    finding_ids: list[FindingReferenceId] = Field(
        min_length=1,
        max_length=20,
    )

    @field_validator("text")
    @classmethod
    def reject_empty_or_control_text(cls, value: str) -> str:
        if not value.strip() or any(
            unicodedata.category(character).startswith("C")
            for character in value
        ):
            msg = "must be non-empty text without control characters"
            raise ValueError(msg)

        return value


class QaNoteDraftResponse(_StrictResponse):
    summary: list[QaNoteDraftItemResponse] = Field(max_length=20)
    what_changed: list[QaNoteDraftItemResponse] = Field(max_length=20)
    what_to_test: list[QaNoteDraftItemResponse] = Field(max_length=20)
    regression_risks: list[QaNoteDraftItemResponse] = Field(max_length=20)
    edge_cases: list[QaNoteDraftItemResponse] = Field(max_length=20)
    notes: list[QaNoteDraftItemResponse] = Field(max_length=20)


@dataclass(frozen=True, slots=True)
class VerifiedFinding:
    id: str
    category: FindingCategory
    text: str
    source_path: str
    chunk_index: int


@dataclass(frozen=True, slots=True)
class ChunkAnalysis:
    findings: tuple[VerifiedFinding, ...]


@dataclass(frozen=True, slots=True)
class QaNoteDraftItem:
    text: str
    finding_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class QaNoteDraft:
    summary: tuple[QaNoteDraftItem, ...]
    what_changed: tuple[QaNoteDraftItem, ...]
    what_to_test: tuple[QaNoteDraftItem, ...]
    regression_risks: tuple[QaNoteDraftItem, ...]
    edge_cases: tuple[QaNoteDraftItem, ...]
    notes: tuple[QaNoteDraftItem, ...]
