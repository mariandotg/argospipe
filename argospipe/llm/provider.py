from typing import Protocol

from pydantic import BaseModel

from argospipe.config import CandidateProfile, ModelPrice, Preferences
from argospipe.core.models import JobRecord
from argospipe.core.schemas import ApplicationKit, MatchResult
from argospipe.llm.schemas import FillAnswers, ProfileExtraction


class Usage(BaseModel):
    tokens_in: int
    tokens_out: int


class LLMProvider(Protocol):
    async def extract_profile(self, cv_text: str) -> tuple[ProfileExtraction, Usage]: ...

    async def match(
        self,
        profile: CandidateProfile,
        preferences: Preferences,
        job: JobRecord,
    ) -> tuple[MatchResult, Usage]: ...

    async def kit(
        self, profile: CandidateProfile, cv_variants: dict[str, list[str]], job: JobRecord
    ) -> tuple[ApplicationKit, Usage]: ...


class FillProvider(Protocol):
    async def fill(
        self,
        profile: CandidateProfile,
        facts: dict[str, str],
        job: JobRecord,
        fields: list[dict[str, object]],
    ) -> tuple[FillAnswers, Usage]: ...


def cost_usd(usage: Usage, price: ModelPrice) -> float:
    return (
        usage.tokens_in * price.input_per_mtok + usage.tokens_out * price.output_per_mtok
    ) / 1_000_000
