from typing import Any

from argospipe.config import Config
from argospipe.llm.anthropic import AnthropicProvider
from argospipe.llm.common import require_model_pricing
from argospipe.llm.openai import OpenAIProvider
from argospipe.llm.provider import FillProvider, LLMProvider


def make_provider(
    config: Config,
    *,
    anthropic_client: Any | None = None,
    openai_client: Any | None = None,
) -> LLMProvider:
    require_model_pricing(config.model, config.pricing)
    if config.provider == "anthropic":
        return AnthropicProvider(config.model, client=anthropic_client)
    if config.provider == "openai":
        return OpenAIProvider(config.model, pricing=config.pricing, client=openai_client)
    raise AssertionError(f"Unknown LLM provider: {config.provider!r}")


def fill_config(config: Config) -> Config:
    """The config with the cheap fill model in place of the matching model."""
    model = config.fill_model or config.model
    provider = config.fill_provider or (
        "anthropic" if model.startswith("claude-") else config.provider
    )
    return config.model_copy(update={"provider": provider, "model": model})


def make_fill_provider(config: Config) -> FillProvider:
    config = fill_config(config)
    require_model_pricing(config.model, config.pricing)
    if config.provider == "anthropic":
        return AnthropicProvider(config.model)
    return OpenAIProvider(config.model, pricing=config.pricing)
