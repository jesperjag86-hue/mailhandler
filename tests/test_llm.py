import json
from typing import Any

import pytest

from fakes import FakeMailbox, make_message
from hyperparams import ClassifyParams, ParseParams, RunSettings
from mail_router.classifiers.gemini import gemini_generate, gemma_prompt
from mail_router.classifiers.llm import (
    SCHEMA,
    ClassifyError,
    LLMClassifier,
    RateLimiter,
    json_text,
    parse_reply,
)
from mail_router.mailbox import Attachment
from mail_router.pdf import PdfParseError
from mail_router.topics import Topic

PDF = b"%PDF-1.4 invoice"


class FakeParser:
    def __init__(self, text: str = "INVOICE FT-88213 Total EUR 2,175.00", fail: bool = False) -> None:
        self.text = text
        self.fail = fail
        self.calls = 0

    def parse(self, data: bytes) -> str:
        self.calls += 1
        if self.fail:
            raise PdfParseError("broken")
        return self.text


class FakeModel:
    def __init__(self, reply: str | Exception) -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    def __call__(self, model: str, system: str, prompt: str, schema: dict[str, Any], temperature: float) -> str:
        self.calls.append({"model": model, "system": system, "prompt": prompt, "schema": schema, "t": temperature})
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class NoWait(RateLimiter):
    def __init__(self) -> None:
        super().__init__(RunSettings(), sleep=lambda seconds: None)


def reply(topic: str, confidence: float = 0.9, reason: str = "looks like it") -> str:
    return json.dumps({"topic": topic, "confidence": confidence, "reason": reason})


def make(model: FakeModel, parser: FakeParser | None = None, mailbox: FakeMailbox | None = None,
         provider: str = "gemini", **params: Any) -> LLMClassifier:
    box = mailbox or FakeMailbox()
    return LLMClassifier(
        ClassifyParams(**params), ParseParams(max_chars_per_pdf=20), RunSettings(), parser or FakeParser(),
        box.fetch_attachments, provider=provider, generate=model, limiter=NoWait(),
    )


def test_reads_parsed_pdf_and_returns_topic() -> None:
    box = FakeMailbox()
    message = make_message("m1", "Documents", "Please see attached.", has_attachments=True)
    box.add(message, attachments=[Attachment("FT.pdf", "application/pdf", PDF),
                                  Attachment("logo.png", "image/png", b"\x89PNG")])
    model = FakeModel(reply("Invoice"))
    classifier = make(model, mailbox=box)

    assert classifier.classify(message) is Topic.INVOICE
    call = model.calls[0]
    assert call["model"] == "gemini-3.5-flash-lite"
    assert call["schema"] is SCHEMA
    assert call["t"] == 0.0
    assert "Subject: Documents" in call["prompt"]
    assert "[1] FT.pdf (application/pdf, 1 KB)\nINVOICE FT-88213 Tot" in call["prompt"]  # clipped to 20 chars
    assert "[2] logo.png (image/png" in call["prompt"]
    assert classifier.last is not None and classifier.last.source == "model"


def test_no_attachments_listed_as_none() -> None:
    model = FakeModel(reply("Q&A"))
    assert make(model).classify(make_message("m1", "Am I covered?")) is Topic.QA
    assert "(none)" in model.calls[0]["prompt"]


def test_low_confidence_goes_to_other() -> None:
    classifier = make(FakeModel(reply("Invoice", 0.3)))
    assert classifier.classify(make_message("m1", "Hmm")) is Topic.OTHER
    assert classifier.last is not None
    assert classifier.last.source == "low confidence"
    assert "Invoice?" in classifier.last.reason


def test_model_error_falls_back_to_keywords() -> None:
    classifier = make(FakeModel(RuntimeError("quota")))
    assert classifier.classify(make_message("m1", "Faktura 12")) is Topic.INVOICE
    assert classifier.last is not None and classifier.last.source == "fallback"


def test_nonsense_reply_falls_back_to_other_when_configured() -> None:
    classifier = make(FakeModel("I think it is spam"), fallback="other")
    assert classifier.classify(make_message("m1", "Faktura 12")) is Topic.OTHER


def test_unreadable_pdf_is_still_classified() -> None:
    box = FakeMailbox()
    message = make_message("m1", "Scan", has_attachments=True)
    box.add(message, attachments=[Attachment("scan.pdf", "application/pdf", PDF)])
    model = FakeModel(reply("Other", 0.8))
    assert make(model, FakeParser(fail=True), box).classify(message) is Topic.OTHER
    assert "(the PDF could not be read)" in model.calls[0]["prompt"]


def test_parse_reply() -> None:
    assert parse_reply('```json\n{"topic": "compare policy.", "confidence": 2, "reason": "x"}\n```') == (
        Topic.COMPARE_POLICY, 1.0, "x")
    with pytest.raises(ClassifyError, match="unknown topic"):
        parse_reply('{"topic": "Spam", "confidence": 1}')
    with pytest.raises(ClassifyError, match="not JSON"):
        parse_reply("nope")
    with pytest.raises(ClassifyError, match="not a number"):
        parse_reply('{"topic": "Other", "confidence": "high"}')
    with pytest.raises(ClassifyError, match="not a JSON object"):
        parse_reply("[1]")


def test_json_text() -> None:
    assert json_text('Sure! {"a": 1} done') == '{"a": 1}'
    assert json_text("plain") == "plain"


def test_gemma_prompt_contains_schema() -> None:
    text = gemma_prompt("System.", "Prompt.", SCHEMA)
    assert text.startswith("System.\n\nPrompt.")
    assert '"enum": ["Invoice", "New policy", "Compare policy", "Q&A", "Other"]' in text


def test_missing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with pytest.raises(ClassifyError, match="GEMINI_API_KEY"):
        gemini_generate(1)


def test_gemini_generate_builds_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    from google import genai

    sent: list[dict[str, Any]] = []

    class Models:
        def generate_content(self, model: str, contents: str, config: Any) -> Any:
            sent.append({"model": model, "contents": contents, "config": config})
            return type("R", (), {"text": reply("Invoice")})()

    class Client:
        def __init__(self, **kwargs: Any) -> None:
            self.models = Models()

    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(genai, "Client", Client)
    generate = gemini_generate(2)
    assert parse_reply(generate("gemini-x", "sys", "prompt", SCHEMA, 0.0))[0] is Topic.INVOICE
    assert sent[0]["config"].system_instruction == "sys"
    assert sent[0]["config"].response_mime_type == "application/json"
    generate("gemma-4-31b-it", "sys", "prompt", SCHEMA, 0.0)
    assert sent[1]["config"].system_instruction is None
    assert sent[1]["contents"].startswith("sys\n\nprompt")


def test_rate_limiter_spaces_calls() -> None:
    waits: list[float] = []
    limiter = RateLimiter(RunSettings(llm_requests_per_minute={"m": 60}), sleep=waits.append)
    limiter.acquire("m")
    limiter.acquire("m")
    assert waits and 0.9 < waits[0] <= 1.0
    RateLimiter(RunSettings(llm_default_requests_per_minute=0), sleep=waits.append).acquire("other")
    assert len(waits) == 1


def test_provider_picks_its_model() -> None:
    model = FakeModel(reply("Invoice"))
    make(model, provider="mistral").classify(make_message("m1", "Hi"))
    assert model.calls[0]["model"] == "ministral-3b-latest"
    model = FakeModel(reply("Invoice"))
    make(model, provider="mistral", mistral_model="mistral-small-latest").classify(make_message("m1", "Hi"))
    assert model.calls[0]["model"] == "mistral-small-latest"


def test_missing_mistral_key_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    box = FakeMailbox()
    classifier = LLMClassifier(ClassifyParams(), ParseParams(), RunSettings(), FakeParser(), box.fetch_attachments,
                               provider="mistral", limiter=NoWait())
    assert classifier.classify(make_message("m1", "Faktura 12")) is Topic.INVOICE
    assert classifier.last is not None and classifier.last.source == "fallback"
