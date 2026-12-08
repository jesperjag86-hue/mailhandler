"""Classifier backed by a local Ollama model, with keyword fallback."""

import logging

import requests

from mail_router.classifiers.keywords import BODY_CHARS, KeywordClassifier
from mail_router.mailbox import Message
from mail_router.topics import Topic

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 120

TOPIC_DESCRIPTIONS = {
    Topic.INVOICE: "an invoice, credit note or payment request",
    Topic.NEW_POLICY: "a new insurance policy or policy terms to be registered",
    Topic.COMPARE_POLICY: "a request to compare an old and a new insurance policy, or a renewal",
    Topic.QA: "a question from a customer, for example about coverage",
    Topic.OTHER: "anything else",
}


def build_prompt(message: Message) -> str:
    """Build the classification prompt for one message."""
    topics = "\n".join(f"{t.value}: {d}" for t, d in TOPIC_DESCRIPTIONS.items())
    return (
        "You sort incoming business email into exactly one topic.\n"
        "The email may be written in English, Danish, Dutch or German.\n\n"
        f"Topics:\n{topics}\n\n"
        "Answer with only the topic name, nothing else.\n\n"
        f"<email>\nSubject: {message.subject}\n\n{message.body_text[:BODY_CHARS]}\n</email>"
    )


def parse_answer(answer: str) -> Topic | None:
    """Match the model answer to a topic, ignoring case, spaces and a trailing period."""
    cleaned = answer.strip().rstrip(".").strip().lower()
    matches = [t for t in Topic if t.value.lower() == cleaned]
    return matches[0] if matches else None


class OllamaClassifier:
    """Asks a local Ollama model and falls back to keywords on any problem."""

    def __init__(
        self,
        url: str,
        model: str,
        fallback: KeywordClassifier | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self._url = url.rstrip("/") + "/api/generate"
        self._model = model
        self._fallback = fallback or KeywordClassifier()
        self._session = session or requests.Session()

    def classify(self, message: Message) -> Topic:
        """Classify a message, using keywords if Ollama fails or answers oddly."""
        topic: Topic | None = None
        try:
            response = self._session.post(
                self._url,
                json={
                    "model": self._model,
                    "prompt": build_prompt(message),
                    "stream": False,
                    "options": {"temperature": 0},
                },
                timeout=TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            answer = str(response.json().get("response", ""))
            topic = parse_answer(answer)
            if topic is None:
                log.warning("Ollama gave an unknown topic %r, using keywords", answer[:80])
        except (requests.RequestException, ValueError) as exc:
            log.warning("Ollama classification failed (%s), using keywords", type(exc).__name__)
        if topic is None:
            topic = self._fallback.classify(message)
        return topic
