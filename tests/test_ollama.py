import json

import pytest
import requests
import responses

from fakes import make_message
from mail_router.classifiers import build_classifier
from mail_router.classifiers.keywords import KeywordClassifier
from mail_router.classifiers.ollama import OllamaClassifier, build_prompt, parse_answer
from mail_router.config import Settings
from mail_router.topics import Topic

URL = "http://ollama.test:11434"
API = f"{URL}/api/generate"


@pytest.fixture
def classifier() -> OllamaClassifier:
    return OllamaClassifier(URL, "llama3.2")


@responses.activate
def test_valid_answer(classifier: OllamaClassifier) -> None:
    responses.post(API, json={"response": "Invoice"})
    assert classifier.classify(make_message("1", "Hello", "nothing")) is Topic.INVOICE
    sent = json.loads(responses.calls[0].request.body or b"{}")
    assert sent["model"] == "llama3.2"
    assert sent["stream"] is False
    assert sent["options"]["temperature"] == 0
    assert "<email>" in sent["prompt"]


@responses.activate
def test_answer_with_period_and_case(classifier: OllamaClassifier) -> None:
    responses.post(API, json={"response": "  compare POLICY.\n"})
    assert classifier.classify(make_message("1")) is Topic.COMPARE_POLICY


@responses.activate
def test_unknown_answer_falls_back(classifier: OllamaClassifier) -> None:
    responses.post(API, json={"response": "Spam"})
    assert classifier.classify(make_message("1", "Faktura 12")) is Topic.INVOICE


@responses.activate
def test_connection_error_falls_back(classifier: OllamaClassifier) -> None:
    responses.post(API, body=requests.ConnectionError("down"))
    assert classifier.classify(make_message("1", "Ny police")) is Topic.NEW_POLICY


@responses.activate
def test_http_error_falls_back(classifier: OllamaClassifier) -> None:
    responses.post(API, status=500)
    assert classifier.classify(make_message("1", "Hello")) is Topic.OTHER


def test_parse_answer() -> None:
    assert parse_answer("q&a") is Topic.QA
    assert parse_answer("New policy.") is Topic.NEW_POLICY
    assert parse_answer("maybe invoice") is None


def test_prompt_mentions_languages_and_topics() -> None:
    prompt = build_prompt(make_message("1", "Subj", "Body"))
    for word in ("English", "Danish", "Dutch", "German", "Compare policy", "Q&A"):
        assert word in prompt


def test_factory() -> None:
    from hyperparams import ClassifyParams, RouterConfig
    from mail_router.classifiers.llm import LLMClassifier

    default = build_classifier(Settings())  # hyperparams default
    assert isinstance(default, LLMClassifier) and default.provider == "mistral"
    gemini = build_classifier(Settings(classifier="gemini"))
    assert isinstance(gemini, LLMClassifier) and gemini.model == "gemini-3.5-flash-lite"
    assert isinstance(build_classifier(Settings(classifier="keywords")), KeywordClassifier)
    assert isinstance(build_classifier(Settings(classifier="ollama")), OllamaClassifier)
    config = RouterConfig(classify=ClassifyParams(provider="keywords"))
    assert isinstance(build_classifier(Settings(), config), KeywordClassifier)
    with pytest.raises(ValueError, match="Unknown classifier"):
        build_classifier(Settings(), RouterConfig(classify=ClassifyParams(provider="magic")))
