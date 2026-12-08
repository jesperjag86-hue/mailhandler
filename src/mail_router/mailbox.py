"""Backend independent mailbox abstraction used by the processor."""

import hashlib
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class Message:
    """An email message as seen by the processor."""

    id: str
    subject: str
    sender: str
    received: datetime
    body_text: str
    categories: tuple[str, ...]
    has_attachments: bool
    to: str = ""
    internet_message_id: str = ""

    @property
    def mail_id(self) -> str:
        """Short stable id for this mail, used as the Horizon task key.

        Based on the Internet message id when present, because the mailbox id
        changes when a message is moved.
        """
        key = self.internet_message_id or self.id
        return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class Attachment:
    """A file attachment with its content."""

    name: str
    content_type: str
    data: bytes


class FlagStatus(Enum):
    """Outlook follow up flag status."""

    NOT_FLAGGED = "notFlagged"
    FLAGGED = "flagged"
    COMPLETE = "complete"


class Mailbox(Protocol):
    """Operations the processor needs from a mailbox backend."""

    def ensure_folder(self, name: str, parent_id: str | None) -> str:
        """Return the id of child folder name, creating it if needed. None parent means Inbox."""
        ...

    def fetch_unflagged(self, limit: int) -> list[Message]:
        """Return up to limit unflagged messages from the Inbox."""
        ...

    def fetch_flagged_with_category(self, category: str, limit: int) -> list[Message]:
        """Return up to limit flagged Inbox messages carrying the given category."""
        ...

    def update(
        self,
        message_id: str,
        *,
        flag: FlagStatus | None = None,
        categories: list[str] | None = None,
        is_read: bool | None = None,
    ) -> None:
        """Update only the given fields of a message."""
        ...

    def move(self, message_id: str, folder_id: str) -> str:
        """Move a message and return its new id."""
        ...

    def fetch_attachments(self, message: Message) -> list[Attachment]:
        """Return the file attachments of a message with their content."""
        ...

    def save_attachments(self, message: Message, target_dir: Path) -> list[Path]:
        """Save file attachments below target_dir and return the written paths."""
        ...
