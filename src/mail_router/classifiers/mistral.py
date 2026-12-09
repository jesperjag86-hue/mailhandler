"""Mistral (La Plateforme chat completions API) as the language model behind LLMClassifier.

Key: MISTRAL_API_KEY, from console.mistral.ai. The free "Experiment" plan needs no card,
only a verified phone number; its rate limits are low (see RunSettings in hyperparams.py),
and Mistral may use free plan prompts to train its models unless you opt out in the console.

Plain HTTP with requests, so no extra SDK. The reply is forced into the topic JSON schema
with Mistral's structured output (response_format json_schema).
"""

import os
import time
from collections.abc import Callable
from typing import Any

import requests

from mail_router.classifiers.llm import ClassifyError, GenerateFn

API_URL = "https://api.mistral.ai/v1/chat/completions"
TIMEOUT_SECONDS = 60
RETRY_STATUSES = {429, 500, 502, 503, 504}


def wait_seconds(response: requests.Response | None, attempt: int) -> float:
    """The wait Mistral asks for (Retry After header), else 5, 10, 20 and so on, at most 60 seconds."""
    header = response.headers.get("Retry-After", "") if response is not None else ""
    try:
        result = float(header)
    except ValueError:
        result = 5.0 * 2**attempt
    return min(60.0, max(0.0, result))


def mistral_generate(
    retries: int,
    session: requests.Session | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> GenerateFn:
    """A generate function calling Mistral. Retries 429 (rate limit) and server errors."""
    key = os.environ.get("MISTRAL_API_KEY", "").strip()
    if not key:
        raise ClassifyError("MISTRAL_API_KEY is not set: add it to the .env file")
    http = session or requests.Session()
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json"}

    def generate(model: str, system: str, prompt: str, schema: dict[str, Any], temperature: float) -> str:
        body = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "temperature": temperature,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "route", "schema": schema, "strict": True},
            },
        }
        response: requests.Response | None = None
        for attempt in range(retries + 1):
            response = None
            try:
                response = http.post(API_URL, json=body, headers=headers, timeout=TIMEOUT_SECONDS)
            except (requests.ConnectionError, requests.Timeout):
                if attempt == retries:
                    raise
            if response is not None and response.status_code not in RETRY_STATUSES:
                break
            if attempt < retries:
                sleep(wait_seconds(response, attempt))
        if response is None:
            raise ClassifyError("Mistral could not be reached")
        if response.status_code >= 400:
            raise ClassifyError(f"Mistral answered {response.status_code}: {response.text[:200]}")
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ClassifyError("Mistral's reply has no message") from exc
        if isinstance(content, list):  # content chunks
            content = "".join(str(chunk.get("text", "")) for chunk in content if isinstance(chunk, dict))
        return str(content or "")

    return generate
