"""Classifier backed by a language model (Gemini or Mistral), reading the mail and its parsed PDFs.

The model returns a topic, a confidence and a short reason as JSON. A topic
below ClassifyParams.min_confidence becomes Other, so a person routes the mail.
When the model cannot be reached or answers nonsense, ClassifyParams.fallback
decides: the keyword rules, or Other.
"""

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from hyperparams import TOPIC_NAMES, ClassifyParams, ParseParams, RunSettings
from mail_router.apps import is_pdf
from mail_router.classifiers.keywords import KeywordClassifier
from mail_router.mailbox import Attachment, Message
from mail_router.pdf import PdfParseError, PdfParser
from mail_router.topics import Topic

log = logging.getLogger(__name__)

# (model, system, prompt, JSON schema, temperature) to reply text
GenerateFn = Callable[[str, str, str, dict[str, Any], float], str]
AttachmentsFn = Callable[[Message], list[Attachment]]

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "topic": {"type": "string", "enum": list(TOPIC_NAMES)},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
    },
    "required": ["topic", "confidence", "reason"],
}


class ClassifyError(Exception):
    """The model gave no usable answer."""


@dataclass(frozen=True)
class Verdict:
    """What the classifier decided and why."""

    topic: Topic
    confidence: float
    reason: str
    source: str  # "model", "low confidence" or "fallback"


def json_text(text: str) -> str:
    """The JSON object in a reply, without code fences or text around it."""
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    start, end = text.find("{"), text.rfind("}")
    if fenced:
        result = fenced.group(1)
    elif 0 <= start < end:
        result = text[start : end + 1]
    else:
        result = text.strip()
    return result


def parse_reply(text: str) -> tuple[Topic, float, str]:
    """Read topic, confidence and reason from the model reply."""
    try:
        data = json.loads(json_text(text))
    except ValueError as exc:
        raise ClassifyError(f"reply is not JSON: {text[:80]!r}") from exc
    if not isinstance(data, dict):
        raise ClassifyError("reply is not a JSON object")
    name = str(data.get("topic", "")).strip().rstrip(".").lower()
    matches = [t for t in Topic if t.value.lower() == name]
    if not matches:
        raise ClassifyError(f"unknown topic {data.get('topic')!r}")
    try:
        confidence = min(1.0, max(0.0, float(data.get("confidence", 0.0))))
    except (TypeError, ValueError) as exc:
        raise ClassifyError("confidence is not a number") from exc
    return matches[0], confidence, str(data.get("reason", ""))[:300]


class RateLimiter:
    """Spaces calls evenly so the free tier limit per model is not exceeded."""

    def __init__(self, run: RunSettings, sleep: Callable[[float], None] = time.sleep) -> None:
        self._run = run
        self._sleep = sleep
        self._next: dict[str, float] = {}

    def acquire(self, model: str) -> None:
        """Wait until the model may be called again."""
        per_minute = self._run.llm_requests_per_minute.get(model, self._run.llm_default_requests_per_minute)
        interval = 60.0 / per_minute if per_minute > 0 else 0.0
        now = time.monotonic()
        slot = max(now, self._next.get(model, 0.0))
        self._next[model] = slot + interval
        if slot > now:
            self._sleep(slot - now)


PROVIDERS = ("gemini", "mistral")


def generator_for(provider: str, retries: int) -> GenerateFn:
    """The generate function for a provider; the SDK or HTTP client is set up on first use."""
    if provider == "gemini":
        from mail_router.classifiers.gemini import gemini_generate

        result = gemini_generate(retries)
    elif provider == "mistral":
        from mail_router.classifiers.mistral import mistral_generate

        result = mistral_generate(retries)
    else:
        raise ClassifyError(f"no language model provider {provider!r}: use one of {PROVIDERS}")
    return result


class LLMClassifier:
    """Asks a language model for the topic, using the mail text and the parsed PDFs."""

    def __init__(
        self,
        params: ClassifyParams,
        parse: ParseParams,
        run: RunSettings,
        parser: PdfParser,
        attachments: AttachmentsFn,
        provider: str = "gemini",
        generate: GenerateFn | None = None,
        limiter: RateLimiter | None = None,
    ) -> None:
        self._params = params
        self.provider = provider
        self.model = params.model_for(provider)
        self._label = provider.capitalize()
        self._parse = parse
        self._run = run
        self._parser = parser
        self._attachments = attachments
        self._generate = generate
        self._limiter = limiter or RateLimiter(run)
        self._keywords = KeywordClassifier()
        self.last: Verdict | None = None

    def _generator(self) -> GenerateFn:
        if self._generate is None:
            self._generate = generator_for(self.provider, self._run.llm_retries)
        return self._generate

    def describe_attachments(self, message: Message) -> str:
        """Attachment names, with the parsed text of every PDF."""
        parts: list[str] = []
        files = self._attachments(message) if message.has_attachments else []
        for number, attachment in enumerate(files, 1):
            size_kb = max(1, len(attachment.data) // 1024)
            header = f"[{number}] {attachment.name} ({attachment.content_type}, {size_kb} KB)"
            text = ""
            if is_pdf(attachment):
                try:
                    text = self._parser.parse(attachment.data)[: self._parse.max_chars_per_pdf]
                except PdfParseError as exc:
                    log.warning("Could not parse %s: %s", attachment.name, exc)
                    text = "(the PDF could not be read)"
            parts.append(f"{header}\n{text.strip()}" if text.strip() else header)
        return "\n\n".join(parts) or "(none)"

    def build_prompt(self, message: Message) -> str:
        """The user prompt for one mail."""
        values = {
            "sender": message.sender,
            "to": message.to,
            "subject": message.subject,
            "body": message.body_text[: self._params.body_chars],
            "attachments": self.describe_attachments(message),
        }
        prompt = self._params.prompt
        for key, value in values.items():
            prompt = prompt.replace("{" + key + "}", value)
        return prompt

    def decide(self, message: Message) -> Verdict:
        """Classify and explain."""
        verdict: Verdict | None = None
        model = self.model
        try:
            prompt = self.build_prompt(message)
            generate = self._generator()
            self._limiter.acquire(model)
            topic, confidence, reason = parse_reply(
                generate(model, self._params.system_prompt, prompt, SCHEMA, self._params.temperature)
            )
            if confidence < self._params.min_confidence:
                verdict = Verdict(Topic.OTHER, confidence, f"Unsure ({topic.value}?): {reason}", "low confidence")
            else:
                verdict = Verdict(topic, confidence, reason, "model")
        except Exception as exc:
            log.warning("%s classification failed (%s: %s), using %s", self._label, type(exc).__name__, exc,
                        self._params.fallback)
        if verdict is None:
            fallback = self._keywords.classify(message) if self._params.fallback == "keywords" else Topic.OTHER
            reason = f"{self._label} gave no answer; {self._params.fallback} decided"
            verdict = Verdict(fallback, 0.0, reason, "fallback")
        log.info("%s: %r is %s (%.2f, %s): %s", self._label, message.subject, verdict.topic.value, verdict.confidence,
                 verdict.source, verdict.reason)
        self.last = verdict
        return verdict

    def classify(self, message: Message) -> Topic:
        """Return the topic for a message."""
        return self.decide(message).topic
