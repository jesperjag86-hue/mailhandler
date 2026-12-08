"""In memory Mailbox used by the processor tests."""

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mail_router.files import message_folder, write_attachments
from mail_router.mailbox import Attachment, FlagStatus, Message

INBOX = "inbox"


@dataclass
class StoredMessage:
    message: Message
    folder_id: str = INBOX
    flag: FlagStatus = FlagStatus.NOT_FLAGGED
    is_read: bool = False
    attachments: list[Attachment] = field(default_factory=list)


def make_message(
    msg_id: str,
    subject: str = "Hello",
    body: str = "",
    *,
    sender: str = "someone@example.com",
    categories: tuple[str, ...] = (),
    received: datetime | None = None,
    has_attachments: bool = False,
) -> Message:
    return Message(
        id=msg_id,
        subject=subject,
        sender=sender,
        received=received or datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
        body_text=body,
        categories=categories,
        has_attachments=has_attachments,
        to="ai@company.test",
        internet_message_id=f"<{msg_id}@example.com>",
    )


class FakeMailbox:
    """Implements the Mailbox protocol in memory and records every call."""

    def __init__(self) -> None:
        self.messages: dict[str, StoredMessage] = {}
        self.folders: dict[str, tuple[str, str]] = {}  # id: (parent id, name)
        self.calls: list[tuple[str, Any]] = []
        self.fail_update_when: Any = None
        self.fail_move = False
        self._next_id = 0

    # helpers for tests
    def add(
        self,
        message: Message,
        *,
        flag: FlagStatus = FlagStatus.NOT_FLAGGED,
        is_read: bool = False,
        attachments: list[Attachment] | None = None,
    ) -> None:
        self.messages[message.id] = StoredMessage(
            message, flag=flag, is_read=is_read, attachments=list(attachments or [])
        )

    def stored(self, message_id: str) -> StoredMessage:
        return self.messages[message_id]

    def folder_path(self, folder_id: str) -> str:
        parts: list[str] = []
        current = folder_id
        while current != INBOX:
            parent, name = self.folders[current]
            parts.append(name)
            current = parent
        parts.append("Inbox")
        return "/".join(reversed(parts))

    def _in_inbox(self) -> list[StoredMessage]:
        return [s for s in self.messages.values() if s.folder_id == INBOX]

    # protocol
    def ensure_folder(self, name: str, parent_id: str | None) -> str:
        parent = parent_id or INBOX
        self.calls.append(("ensure_folder", (name, parent)))
        found = [fid for fid, (p, n) in self.folders.items() if p == parent and n == name]
        if found:
            folder_id = found[0]
        else:
            self._next_id += 1
            folder_id = f"folder{self._next_id}"
            self.folders[folder_id] = (parent, name)
        return folder_id

    def fetch_unflagged(self, limit: int) -> list[Message]:
        self.calls.append(("fetch_unflagged", limit))
        found = [s.message for s in self._in_inbox() if s.flag == FlagStatus.NOT_FLAGGED]
        return found[:limit]

    def fetch_flagged_with_category(self, category: str, limit: int) -> list[Message]:
        self.calls.append(("fetch_flagged_with_category", category))
        found = [
            s.message
            for s in self._in_inbox()
            if s.flag == FlagStatus.FLAGGED and category in s.message.categories
        ]
        return found[:limit]

    def update(
        self,
        message_id: str,
        *,
        flag: FlagStatus | None = None,
        categories: list[str] | None = None,
        is_read: bool | None = None,
    ) -> None:
        kwargs = {"flag": flag, "categories": categories, "is_read": is_read}
        self.calls.append(("update", (message_id, kwargs)))
        if self.fail_update_when is not None and self.fail_update_when(kwargs):
            raise RuntimeError("injected update failure")
        stored = self.messages[message_id]
        if flag is not None:
            stored.flag = flag
        if categories is not None:
            stored.message = replace(stored.message, categories=tuple(categories))
        if is_read is not None:
            stored.is_read = is_read

    def move(self, message_id: str, folder_id: str) -> str:
        self.calls.append(("move", (message_id, folder_id)))
        if self.fail_move:
            raise RuntimeError("injected move failure")
        stored = self.messages.pop(message_id)
        new_id = f"{message_id}_moved"
        stored.message = replace(stored.message, id=new_id)
        stored.folder_id = folder_id
        self.messages[new_id] = stored
        return new_id

    def fetch_attachments(self, message: Message) -> list[Attachment]:
        self.calls.append(("fetch_attachments", message.id))
        return list(self.messages[message.id].attachments)

    def save_attachments(self, message: Message, target_dir: Path) -> list[Path]:
        self.calls.append(("save_attachments", message.id))
        attachments = self.messages[message.id].attachments
        folder = message_folder(target_dir, message.received, message.subject)
        return write_attachments(folder, attachments)
