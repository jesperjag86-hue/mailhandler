"""Classifier protocol and factory."""

from collections.abc import Callable
from typing import Protocol

from hyperparams import RouterConfig
from mail_router.config import Settings
from mail_router.mailbox import Attachment, Message
from mail_router.topics import Topic


class Classifier(Protocol):
    """Anything that maps a message to a topic."""

    def classify(self, message: Message) -> Topic:
        """Return the topic for a message."""
        ...


def provider_name(settings: Settings, config: RouterConfig) -> str:
    """CLASSIFIER from .env when set, else the provider in hyperparams.py."""
    return settings.classifier or config.classify.provider


def build_classifier(
    settings: Settings,
    config: RouterConfig | None = None,
    attachments: Callable[[Message], list[Attachment]] | None = None,
) -> Classifier:
    """Return the classifier for the chosen provider.

    attachments reads a message's attachments; the language models read the PDFs.
    """
    from mail_router.classifiers.keywords import KeywordClassifier
    from mail_router.classifiers.llm import PROVIDERS, LLMClassifier
    from mail_router.classifiers.ollama import OllamaClassifier
    from mail_router.pdf import build_parser

    cfg = config or RouterConfig()
    provider = provider_name(settings, cfg)
    classifier: Classifier
    if provider in PROVIDERS:
        classifier = LLMClassifier(
            cfg.classify,
            cfg.parse,
            cfg.run,
            build_parser(cfg.parse),
            attachments or (lambda message: []),
            provider=provider,
        )
    elif provider == "ollama":
        classifier = OllamaClassifier(settings.ollama_url, cfg.classify.ollama_model)
    elif provider == "keywords":
        classifier = KeywordClassifier()
    else:
        raise ValueError(f"Unknown classifier {provider!r}: use 'mistral', 'gemini', 'ollama' or 'keywords'")
    return classifier
