"""Verify the request parameters OpenAIProvider sends to the endpoint."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import openai
import pytest

from src.providers.openai_provider import OpenAIProvider
from src.providers.types import CompletionMessage, CompletionRequest, ProviderType
from src.utils.llm_pricing import register_custom_prices


@pytest.mark.parametrize(
    ("provider_type", "sent", "absent"),
    [
        (ProviderType.OPENAI, "max_completion_tokens", "max_tokens"),
        (ProviderType.OPENROUTER, "max_tokens", "max_completion_tokens"),
    ],
)
def test_token_limit_parameter_matches_provider(
    monkeypatch: pytest.MonkeyPatch,
    provider_type: ProviderType,
    sent: str,
    absent: str,
) -> None:
    """Send the token limit under the name each backend accepts.

    Purpose:
        OpenAI returns HTTP 400 for `max_tokens` on current models, which
        would fail every gate decision.
    Args:
        monkeypatch: Pytest fixture used to stub the OpenAI client.
        provider_type: Backend under test.
        sent: Parameter name that must carry the limit.
        absent: Parameter name that must not be sent.
    Output:
        None.
    """

    captured: dict[str, Any] = {}

    async def fake_create(**kwargs: Any) -> SimpleNamespace:
        """Record the request and return a minimal completion.

        Purpose:
            Keep the test network-free.
        Args:
            kwargs: Parameters passed to the completions endpoint.
        Output:
            Returns a stub completion response.
        """

        captured.update(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))],
            usage=SimpleNamespace(prompt_tokens=100_000, completion_tokens=0),
            model="gpt-6.1-terra-2026-01-01",
        )

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create))
    )
    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **_: client)

    provider = OpenAIProvider(api_key="sk-stub", provider_type=provider_type)
    request = CompletionRequest(
        messages=[CompletionMessage(role="user", content="hi")], max_tokens=77
    )
    register_custom_prices()
    response = asyncio.run(provider.complete(request))

    assert captured[sent] == 77
    assert absent not in captured
    assert ("temperature" in captured) == (provider_type == ProviderType.OPENROUTER)
    # A dated snapshot name in the response must still be priced. 100K tokens at
    # $1/1M: prompts above 272K tokens are billed at a higher long-context rate.
    assert response.cost.total_cost_usd == pytest.approx(0.10)
