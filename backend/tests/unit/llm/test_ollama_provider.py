
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import BaseModel

from forgeai.llm.exceptions import LLMResponseError
from forgeai.llm.ollama_provider import OllamaProvider


class PlanResponse(BaseModel):
    steps: list[str]


@pytest.fixture
def mock_ollama_client(monkeypatch):
    """Create a mocked Ollama client without requiring a running server."""
    client = Mock()

    monkeypatch.setattr(
        "forgeai.llm.ollama_provider.Client",
        lambda **kwargs: client,
    )

    return client


@pytest.fixture
def provider(mock_ollama_client):
    """Create an OllamaProvider with test configuration."""
    settings = Mock()
    settings.ollama_model = "test-model"
    settings.ollama_base_url = "http://localhost:11434"
    settings.ollama_timeout = 30.0
    settings.ollama_temperature = 0.0

    return OllamaProvider(settings)


def make_ollama_response(content):
    """Build a mock response matching the Ollama chat response structure."""
    return SimpleNamespace(
        message=SimpleNamespace(content=content),
        model="test-model",
        prompt_eval_count=100,
        eval_count=30,
    )


def test_generate_plain_text(provider, mock_ollama_client):
    mock_ollama_client.chat.return_value = make_ollama_response(
        "Inspect the authentication module."
    )

    result = provider.generate(
        prompt="Investigate the authentication bug."
    )

    assert result.content == "Inspect the authentication module."
    assert isinstance(result.content, str)
    assert result.model == "test-model"
    assert result.input_tokens == 100
    assert result.output_tokens == 30


def test_generate_structured_response_returns_pydantic_model(
    provider,
    mock_ollama_client,
):
    mock_ollama_client.chat.return_value = make_ollama_response(
        '{"steps": ["Inspect repository", "Identify root cause"]}'
    )

    result = provider.generate(
        prompt="Create an investigation plan.",
        response_schema=PlanResponse,
    )

    assert isinstance(result.content, PlanResponse)
    assert result.content.steps == [
        "Inspect repository",
        "Identify root cause",
    ]


def test_generate_invalid_structured_response_raises_error(
    provider,
    mock_ollama_client,
):
    mock_ollama_client.chat.return_value = make_ollama_response(
        '{"steps": "this should be a list"}'
    )

    with pytest.raises(
        LLMResponseError,
        match="Ollama returned invalid structured output.",
    ):
        provider.generate(
            prompt="Create an investigation plan.",
            response_schema=PlanResponse,
        )


def test_generate_rejects_empty_prompt(provider, mock_ollama_client):
    with pytest.raises(
        ValueError,
        match="Prompt must be a non-empty string.",
    ):
        provider.generate("   ")

    mock_ollama_client.chat.assert_not_called()
