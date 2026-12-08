"""Rule based classifier using multilingual keywords."""

import re

from mail_router.mailbox import Message
from mail_router.topics import Topic

BODY_CHARS = 3000

# Ordered rules, first match wins. Compare policy comes before New policy because
# comparison mails usually also mention a policy.
RULES: list[tuple[Topic, list[str]]] = [
    (
        Topic.INVOICE,
        [
            "invoice", "credit note", "payment due",
            "faktura", "kreditnota",
            "factuur", "creditnota",
            "rechnung", "gutschrift",
        ],
    ),
    (
        Topic.COMPARE_POLICY,
        [
            "compare", "comparison", "difference", "old policy", "previous policy", "renewal",
            "sammenlign", "forskel", "gamle police", "fornyelse",
            "vergelijk", "verschil", "oude polis", "verlenging",
            "vergleich", "unterschied", "alte police", "verlängerung",
        ],
    ),
    (
        Topic.NEW_POLICY,
        ["new policy", "policy", "police", "polis", "polizze", "vilkår", "voorwaarden", "bedingungen"],
    ),
    (Topic.QA, ["question", "spørgsmål", "vraag", "frage", "?"]),
]


def _pattern(keyword: str) -> re.Pattern[str]:
    """Word boundary match for single words, plain substring for phrases and symbols."""
    if " " in keyword or not re.fullmatch(r"\w+", keyword):
        pattern = re.compile(re.escape(keyword))
    else:
        pattern = re.compile(rf"\b{re.escape(keyword)}\b")
    return pattern


class KeywordClassifier:
    """Classifies by the first rule whose keyword appears in subject or body."""

    def __init__(self, rules: list[tuple[Topic, list[str]]] | None = None) -> None:
        source = RULES if rules is None else rules
        self._rules = [(topic, [_pattern(k.lower()) for k in words]) for topic, words in source]

    def classify_text(self, text: str) -> Topic:
        """Classify free text."""
        lowered = text.lower()
        result = Topic.OTHER
        for topic, patterns in self._rules:
            if any(p.search(lowered) for p in patterns):
                result = topic
                break
        return result

    def classify(self, message: Message) -> Topic:
        """Classify a message using its subject and the start of its body."""
        return self.classify_text(f"{message.subject}\n{message.body_text[:BODY_CHARS]}")
