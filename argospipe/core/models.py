from typing import Literal

from pydantic import BaseModel, Field

from argospipe.config import Modality, Seniority
from argospipe.core.schemas import ApplicationKit, MatchResult


class JobRecord(BaseModel):
    fingerprint: str
    company: str
    title: str
    location: str | None = None
    modality: Modality | None = None
    seniority: Seniority | None = None
    stack: list[str] = Field(default_factory=list)
    lang: str | None = None
    description: str | None = None
    text_hash: str | None = None
    url: str | None = None
    posted_at: str | None = None
    applications_count: int | None = None
    salary_min: int | None = None
    salary_max: int | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    first_seen: str
    last_seen: str
    status: Literal["open", "closed"] = "open"


class Discard(BaseModel):
    fingerprint: str
    stage: Literal["prefiltered_out", "ranked_out"]
    reasons: list[str] = Field(default_factory=list)


class SourceStatus(BaseModel):
    name: str
    ok: bool
    error: str | None = None
    fetched: int
    discarded_rows: int | None = None


class OfferLink(BaseModel):
    fingerprint: str
    source: str
    external_id: str


class Unscored(BaseModel):
    fingerprint: str
    kind: Literal["missing_description", "failed"]
    reasons: list[str] = Field(default_factory=list)


class RunMatch(BaseModel):
    job: JobRecord
    result: MatchResult
    kit: ApplicationKit | None = None


class RunResult(BaseModel):
    run_id: int
    started_at: str
    finished_at: str | None = None
    sources: list[SourceStatus] = Field(default_factory=list)
    new_count: int = 0
    closed_count: int = 0
    discarded_count: int = 0
    missing_description_count: int = 0
    matched_count: int = 0
    failed_count: int = 0
    cost_cap_reached: bool = False
    matches: list[RunMatch] = Field(default_factory=list)
    discards: list[Discard] = Field(default_factory=list)
    links: list[OfferLink] = Field(default_factory=list)
    unscored: list[Unscored] = Field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    kit_cost_usd: float = 0.0
