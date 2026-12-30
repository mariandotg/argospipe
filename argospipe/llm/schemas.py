from typing import Literal

from pydantic import BaseModel, Field

from argospipe.config import Seniority


class Position(BaseModel):
    title: str
    start: str = Field(description="YYYY-MM, or YYYY when the CV gives only the year")
    end: str | None = Field(
        default=None, description="YYYY-MM, or YYYY when the CV gives only the year"
    )


class ProfileExtraction(BaseModel):
    roles: list[str] = Field(default_factory=list)
    seniority: Seniority | None = None
    years_experience: int | None = None
    positions: list[Position] = Field(default_factory=list)
    stack: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    highlights: list[str] = Field(default_factory=list)


class FieldAnswer(BaseModel):
    id: str
    value: str | None
    source: Literal["fact", "profile", "llm"]


class FillAnswers(BaseModel):
    answers: list[FieldAnswer] = Field(default_factory=list)
