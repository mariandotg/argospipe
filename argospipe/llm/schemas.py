from typing import Literal

from pydantic import BaseModel, Field, ValidationInfo, field_validator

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


class FitReason(BaseModel):
    reason: str
    evidence: str


class MatchResult(BaseModel):
    score: int = Field(ge=0, le=100)
    fit_reasons: list[FitReason] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    red_flags: list[str] = Field(default_factory=list)
    seniority_match: Literal["below", "match", "above"]
    remote_eligible: Literal["yes", "no", "unclear"]
    location_restriction: str | None = None
    summary: str


class ApplicationKit(BaseModel):
    cv_variant: str
    note: str
    recruiter_message: str

    @field_validator("cv_variant")
    @classmethod
    def _configured_variant(cls, value: str, info: ValidationInfo) -> str:
        allowed = (info.context or {}).get("cv_variants")
        if allowed is not None and value not in allowed:
            raise ValueError(f"cv_variant must be one of {sorted(allowed)}")
        return value

    @field_validator("note", "recruiter_message")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class FieldAnswer(BaseModel):
    id: str
    value: str | None
    source: Literal["fact", "profile", "llm"]


class FillAnswers(BaseModel):
    answers: list[FieldAnswer] = Field(default_factory=list)
