"""Gateway routing checks against the local LiteLLM proxy."""

import os

import pytest
from dotenv import load_dotenv
from openai import OpenAI

# Force load .env file from working directory
load_dotenv(override=True)


@pytest.fixture(scope="session")
def gateway_client():
    """Shared client pointing to the local LiteLLM gateway."""
    api_key = os.getenv("LITELLM_API_KEY")
    base_url = os.getenv("LITELLM_BASE_URL", "http://localhost:4000/v1")
    return OpenAI(
        base_url=base_url,
        api_key=api_key,
    )


@pytest.mark.parametrize(
    "model_alias",
    [
        # "gemini-flash",
        # "gemini-lite",
        "qwen2.5:14b",
        "qwen2.5-coder:14b",
        "deepseek-coder-v2:16b",
    ],
)
def test_gateway_model_routing(gateway_client: OpenAI, model_alias: str):
    """Verify routing and content generation."""
    response = gateway_client.chat.completions.create(
        model=model_alias,
        messages=[
            {
                "role": "user",
                "content": "Respond with 'OK' and nothing else.",
            }
        ],
        max_tokens=1024,
    )

    # Check response against expectations
    assert response.choices is not None and len(response.choices) > 0
    message_content = response.choices[0].message.content
    assert message_content is not None, f"Model '{model_alias}' returned None content."
    assert "OK" in message_content.upper(), (
        f"Model '{model_alias}' failed to contain 'OK'. Received: '{message_content}'"
    )
