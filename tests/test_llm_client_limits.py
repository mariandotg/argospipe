import pytest

from argospipe.llm import anthropic as anthropic_provider
from argospipe.llm import openai as openai_provider
from argospipe.llm.anthropic import AnthropicProvider
from argospipe.llm.openai import OpenAIProvider


def test_llm_clients_time_out_instead_of_hanging(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(anthropic_provider, "get_api_key", lambda _: "test-key")
    monkeypatch.setattr(openai_provider, "get_api_key", lambda _: "test-key")

    for client in (AnthropicProvider("m").client, OpenAIProvider("m").client):
        assert client.timeout == 60.0
        assert client.max_retries == 1
