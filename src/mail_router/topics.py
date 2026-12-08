"""Topics an email can be classified into."""

from enum import Enum


class Topic(Enum):
    """Topic values double as Outlook category names and folder names."""

    INVOICE = "Invoice"
    NEW_POLICY = "New policy"
    COMPARE_POLICY = "Compare policy"
    QA = "Q&A"
    OTHER = "Other"


def topic_names() -> list[str]:
    """Return the display names of all topics."""
    return [topic.value for topic in Topic]
