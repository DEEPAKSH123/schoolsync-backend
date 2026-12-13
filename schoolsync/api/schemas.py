"""Request bodies, validated by FastAPI. Field names and rules follow openapi.yaml exactly."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Meaning = Literal["student_id", "student_name", "class", "section", "date_of_birth", "admission_date", "house",
                  "class_teacher", "room", "class_strength", "date", "attendance_status", "subject", "exam",
                  "exam_date", "marks", "max_marks", "remarks", "other"]
ColumnType = Literal["text", "integer", "decimal", "date", "boolean"]

# strict=True: "true" is not a boolean and "5" is not a number. A wrong type is a 422, not a guess.
_strict = ConfigDict(strict=True)


class ColumnIn(BaseModel):
    model_config = _strict
    source_name: str = Field(min_length=1, max_length=200)
    meaning: Meaning
    type: ColumnType
    format: str | None = None
    can_be_empty: bool
    part_of_id: bool
    empty_values: list[str] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0, le=1)


class SuggestionIn(BaseModel):
    model_config = _strict
    tenant_id: str | None = None
    dataset: str = Field(pattern=r"^[a-z][a-z0-9_]{0,62}$")
    columns: list[ColumnIn] = Field(min_length=1)


class ColumnOverride(BaseModel):
    model_config = _strict
    source_name: str
    meaning: Meaning | None = None
    type: ColumnType | None = None
    format: str | None = None
    can_be_empty: bool | None = None
    part_of_id: bool | None = None
    empty_values: list[str] | None = None


class ApprovalIn(BaseModel):
    model_config = _strict
    approved_by: str | None = None
    columns: list[ColumnOverride] | None = None


class BuildIn(BaseModel):
    model_config = _strict
    version: int


class JoinSideIn(BaseModel):
    model_config = _strict
    dataset: str
    column: Meaning
    version: int | None = None


class JoinIn(BaseModel):
    model_config = _strict
    left: JoinSideIn
    right: JoinSideIn
