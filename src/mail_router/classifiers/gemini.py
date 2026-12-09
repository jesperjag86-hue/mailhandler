"""Gemini (Google Gen AI SDK) as the language model behind LLMClassifier. Key: GEMINI_API_KEY."""

import json
import os
from typing import Any

from mail_router.classifiers.llm import ClassifyError, GenerateFn


def gemma_prompt(system: str, prompt: str, schema: dict[str, Any]) -> str:
    """One message for models without system instructions or JSON mode."""
    return (
        f"{system.strip()}\n\n{prompt.strip()}\n\n"
        "Answer with only a JSON object (no other text) that matches this JSON schema:\n"
        f"{json.dumps(schema)}"
    )


def gemini_generate(retries: int) -> GenerateFn:
    """A generate function using the Google Gen AI SDK. Key from GEMINI_API_KEY."""
    if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
        raise ClassifyError("GEMINI_API_KEY is not set: add it to the .env file")
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise ClassifyError('google genai is not installed: pip install -e ".[ai]"') from exc

    # The SDK retries 429 (free tier rate limit) and server errors with growing waits.
    retry = types.HttpRetryOptions(attempts=retries + 1, initial_delay=5.0, max_delay=60.0)
    client = genai.Client(http_options=types.HttpOptions(retry_options=retry))

    def generate(model: str, system: str, prompt: str, schema: dict[str, Any], temperature: float) -> str:
        if model.startswith("gemma-"):
            # Gemma takes neither system instructions nor JSON mode.
            contents = gemma_prompt(system, prompt, schema)
            config = types.GenerateContentConfig(temperature=temperature)
        else:
            contents = prompt
            config = types.GenerateContentConfig(
                system_instruction=system,
                response_mime_type="application/json",
                response_json_schema=schema,
                temperature=temperature,
            )
        response = client.models.generate_content(model=model, contents=contents, config=config)
        return response.text or ""

    return generate
