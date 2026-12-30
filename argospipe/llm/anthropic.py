from typing import TypeVar

from anthropic import AsyncAnthropic
from anthropic.types import ToolUseBlock
from pydantic import BaseModel, ValidationError

from argospipe.config import CandidateProfile, Preferences
from argospipe.core.models import JobRecord
from argospipe.core.schemas import ApplicationKit, MatchResult
from argospipe.credentials import get_api_key
from argospipe.llm.common import (
    FILL_PROMPT_VERSION,
    KIT_PROMPT_VERSION,
    LLM_MAX_RETRIES,
    LLM_TIMEOUT_S,
    PROMPT_VERSION,
    LLMOutputError,
    build_fill_content,
    build_kit_content,
    build_match_content,
    load_prompt,
)
from argospipe.llm.provider import Usage
from argospipe.llm.schemas import FillAnswers, ProfileExtraction

_Output = TypeVar("_Output", bound=BaseModel)


class AnthropicProvider:
    def __init__(self, model: str, client: AsyncAnthropic | None = None) -> None:
        self.model = model
        self._client = client

    @property
    def client(self) -> AsyncAnthropic:
        if self._client is None:
            api_key = get_api_key("anthropic")
            self._client = AsyncAnthropic(
                api_key=api_key or None, timeout=LLM_TIMEOUT_S, max_retries=LLM_MAX_RETRIES
            )
        return self._client

    async def _structured(
        self,
        prompt: str,
        content: str,
        schema: type[_Output],
        context: dict[str, object] | None = None,
    ) -> tuple[_Output, Usage]:
        tool_name = "submit_result"
        usage = Usage(tokens_in=0, tokens_out=0)
        for _ in range(2):
            response = await self.client.messages.create(
                model=self.model,
                max_tokens=2048,
                system=prompt,
                messages=[{"role": "user", "content": content}],
                tools=[
                    {
                        "name": tool_name,
                        "description": "Return the requested structured result.",
                        "input_schema": schema.model_json_schema(),
                    }
                ],
                tool_choice={"type": "tool", "name": tool_name},
            )
            usage.tokens_in += response.usage.input_tokens
            usage.tokens_out += response.usage.output_tokens
            tool_output = next(
                (
                    block.input
                    for block in response.content
                    if isinstance(block, ToolUseBlock) and block.name == tool_name
                ),
                None,
            )
            try:
                return schema.model_validate(tool_output, context=context), usage
            except ValidationError:
                continue
        raise LLMOutputError(usage)

    async def extract_profile(self, cv_text: str) -> tuple[ProfileExtraction, Usage]:
        return await self._structured(load_prompt("profile_v2"), cv_text, ProfileExtraction)

    async def match(
        self,
        profile: CandidateProfile,
        preferences: Preferences,
        job: JobRecord,
    ) -> tuple[MatchResult, Usage]:
        content = build_match_content(profile, preferences, job)
        return await self._structured(load_prompt(PROMPT_VERSION), content, MatchResult)

    async def kit(
        self, profile: CandidateProfile, cv_variants: dict[str, list[str]], job: JobRecord
    ) -> tuple[ApplicationKit, Usage]:
        content = build_kit_content(profile, cv_variants, job)
        return await self._structured(
            load_prompt(KIT_PROMPT_VERSION),
            content,
            ApplicationKit,
            context={"cv_variants": set(cv_variants)},
        )

    async def fill(
        self,
        profile: CandidateProfile,
        facts: dict[str, str],
        job: JobRecord,
        fields: list[dict[str, object]],
    ) -> tuple[FillAnswers, Usage]:
        content = build_fill_content(profile, facts, job, fields)
        return await self._structured(load_prompt(FILL_PROMPT_VERSION), content, FillAnswers)
