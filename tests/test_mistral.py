import json
from collections.abc import Callable

import pytest
import requests
import responses

from mail_router.classifiers.llm import SCHEMA, ClassifyError, parse_reply
from mail_router.classifiers.mistral import API_URL, mistral_generate, wait_seconds
from mail_router.config import load_settings
from mail_router.topics import Topic

ANSWER = {"choices": [{"message": {"content": json.dumps({"topic": "New policy", "confidence": 0.9, "reason": "x"})}}]}


@pytest.fixture(autouse=True)
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MISTRAL_API_KEY", "test-key")


def no_sleep(waits: list[float] | None = None) -> Callable[[float], None]:
    return waits.append if waits is not None else lambda seconds: None


@responses.activate
def test_request_and_reply() -> None:
    responses.post(API_URL, json=ANSWER)
    generate = mistral_generate(2, sleep=no_sleep())
    assert parse_reply(generate("ministral-3b-latest", "sys", "prompt", SCHEMA, 0.0))[0] is Topic.NEW_POLICY
    request = responses.calls[0].request
    assert request.headers["Authorization"] == "Bearer test-key"
    body = json.loads(request.body or b"{}")
    assert body["model"] == "ministral-3b-latest"
    assert body["messages"] == [{"role": "system", "content": "sys"}, {"role": "user", "content": "prompt"}]
    assert body["temperature"] == 0.0
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA


@responses.activate
def test_rate_limit_is_retried() -> None:
    responses.post(API_URL, status=429, headers={"Retry-After": "2"})
    responses.post(API_URL, json=ANSWER)
    waits: list[float] = []
    generate = mistral_generate(3, sleep=no_sleep(waits))
    assert "New policy" in generate("m", "s", "p", SCHEMA, 0.0)
    assert waits == [2.0]


@responses.activate
def test_gives_up_after_retries() -> None:
    responses.post(API_URL, status=503)
    waits: list[float] = []
    with pytest.raises(ClassifyError, match="503"):
        mistral_generate(2, sleep=no_sleep(waits))("m", "s", "p", SCHEMA, 0.0)
    assert len(responses.calls) == 3
    assert waits == [5.0, 10.0]


@responses.activate
def test_client_error_is_not_retried() -> None:
    responses.post(API_URL, status=401, json={"message": "Unauthorized"})
    with pytest.raises(ClassifyError, match="401"):
        mistral_generate(3, sleep=no_sleep())("m", "s", "p", SCHEMA, 0.0)
    assert len(responses.calls) == 1


@responses.activate
def test_connection_error_after_retries() -> None:
    responses.post(API_URL, body=requests.ConnectionError("down"))
    with pytest.raises(requests.ConnectionError):
        mistral_generate(1, sleep=no_sleep())("m", "s", "p", SCHEMA, 0.0)


@responses.activate
def test_content_chunks_and_bad_reply() -> None:
    responses.post(API_URL, json={"choices": [{"message": {"content": [{"type": "text", "text": "{}"}]}}]})
    responses.post(API_URL, json={"nothing": True})
    generate = mistral_generate(0, sleep=no_sleep())
    assert generate("m", "s", "p", SCHEMA, 0.0) == "{}"
    with pytest.raises(ClassifyError, match="no message"):
        generate("m", "s", "p", SCHEMA, 0.0)


def test_missing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MISTRAL_API_KEY")
    with pytest.raises(ClassifyError, match="MISTRAL_API_KEY"):
        mistral_generate(1)


def test_wait_seconds() -> None:
    assert wait_seconds(None, 0) == 5.0
    assert wait_seconds(None, 5) == 60.0


def test_classifier_setting() -> None:
    assert load_settings({"CLASSIFIER": "Mistral"}).classifier == "mistral"
