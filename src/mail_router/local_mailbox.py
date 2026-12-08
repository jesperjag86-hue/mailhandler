"""A mailbox on disk: Outlook style .eml files in folders.

Layout, with the root set by LOCAL_MAILBOX_DIR:

    mailbox/Inbox/*.eml                      new mail
    mailbox/Inbox/Processed/Invoice/*.eml    filed mail
    mailbox/state.json                       flag, categories and read state

Outlook keeps flags, categories and read state outside the message itself, so
they live in state.json, keyed by the message id (its path below the root).
Drop .eml files exported from Outlook, or made by the samples command, into
Inbox and the router treats them like mail in a real mailbox.
"""

import json
import logging
import os
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from mail_router.files import message_folder, sanitize_name, unique_path, write_attachments
from mail_router.mailbox import Attachment, FlagStatus, Message

log = logging.getLogger(__name__)

INBOX = "Inbox"
STATE_FILE = "state.json"


class _TextOnly(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def html_to_text(html: str) -> str:
    """Plain text of an HTML body."""
    stripper = _TextOnly()
    stripper.feed(html)
    return " ".join(" ".join(stripper.parts).split())


def _parse(path: Path) -> EmailMessage:
    with path.open("rb") as handle:
        parsed = BytesParser(policy=policy.default).parse(handle)
    if not isinstance(parsed, EmailMessage):
        raise ValueError(f"{path.name} is not a mail")
    return parsed


def _body_text(mail: EmailMessage) -> str:
    text = ""
    part = mail.get_body(preferencelist=("plain", "html"))
    if part is not None:
        content = str(part.get_content())
        text = html_to_text(content) if part.get_content_type() == "text/html" else content
    return text.strip()


def _received(mail: EmailMessage, path: Path) -> datetime:
    received = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    header = mail.get("Date")
    if header:
        try:
            parsed = parsedate_to_datetime(str(header))
            received = parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except (TypeError, ValueError):
            log.debug("Unreadable Date header in %s", path.name)
    return received


class LocalMailbox:
    """Implements the Mailbox protocol on a folder of .eml files."""

    def __init__(self, root: Path) -> None:
        self.root = root
        (root / INBOX).mkdir(parents=True, exist_ok=True)
        self._state_path = root / STATE_FILE
        self._state: dict[str, dict[str, Any]] = self._load_state()

    # state
    def _load_state(self) -> dict[str, dict[str, Any]]:
        state: dict[str, dict[str, Any]] = {}
        if self._state_path.exists():
            try:
                state = dict(json.loads(self._state_path.read_text(encoding="utf8")))
            except (OSError, ValueError):
                log.exception("Mailbox state %s is unreadable, starting empty", self._state_path)
        return state

    def _save_state(self) -> None:
        tmp = self._state_path.with_name(STATE_FILE + ".tmp")
        tmp.write_text(json.dumps(self._state, indent=1, sort_keys=True), encoding="utf8")
        os.replace(tmp, self._state_path)

    def _entry(self, message_id: str) -> dict[str, Any]:
        return self._state.setdefault(
            message_id, {"flag": FlagStatus.NOT_FLAGGED.value, "categories": [], "isRead": False}
        )

    def flag_of(self, message_id: str) -> FlagStatus:
        """Current flag of a message."""
        return FlagStatus(self._entry(message_id)["flag"])

    def is_read(self, message_id: str) -> bool:
        """Current read state of a message."""
        return bool(self._entry(message_id)["isRead"])

    # paths
    def _path(self, item_id: str) -> Path:
        path = (self.root / item_id).resolve()
        if not path.is_relative_to(self.root.resolve()):
            raise ValueError(f"{item_id!r} is outside the mailbox")
        return path

    def _id(self, path: Path) -> str:
        return path.resolve().relative_to(self.root.resolve()).as_posix()

    # reading
    def load(self, message_id: str) -> Message:
        """Read one message from disk."""
        path = self._path(message_id)
        mail = _parse(path)
        entry = self._entry(message_id)
        recipients = [address for _, address in getaddresses([str(v) for v in mail.get_all("To", [])])]
        return Message(
            id=message_id,
            subject=str(mail.get("Subject", "")),
            sender=parseaddr(str(mail.get("From", "")))[1],
            received=_received(mail, path),
            body_text=_body_text(mail),
            categories=tuple(entry["categories"]),
            has_attachments=any(True for _ in mail.iter_attachments()),
            to=", ".join(r for r in recipients if r),
            internet_message_id=str(mail.get("Message-ID", "")).strip(),
        )

    def _inbox_messages(self) -> list[Message]:
        paths = sorted((self.root / INBOX).glob("*.eml"), key=lambda p: (p.stat().st_mtime, p.name))
        messages: list[Message] = []
        for path in paths:
            try:
                messages.append(self.load(self._id(path)))
            except (OSError, ValueError):
                log.exception("Skipping unreadable mail %s", path.name)
        return messages

    def fetch_unflagged(self, limit: int) -> list[Message]:
        """Unflagged mail in the Inbox, oldest first."""
        found = [m for m in self._inbox_messages() if self.flag_of(m.id) is FlagStatus.NOT_FLAGGED]
        return found[:limit]

    def fetch_flagged_with_category(self, category: str, limit: int) -> list[Message]:
        """Flagged Inbox mail with the category."""
        found = [
            m
            for m in self._inbox_messages()
            if self.flag_of(m.id) is FlagStatus.FLAGGED and category in m.categories
        ]
        return found[:limit]

    # changing
    def ensure_folder(self, name: str, parent_id: str | None) -> str:
        """Create the folder below parent (the Inbox when None) and return its id."""
        folder = self._path(parent_id or INBOX) / sanitize_name(name)
        folder.mkdir(parents=True, exist_ok=True)
        return self._id(folder)

    def update(
        self,
        message_id: str,
        *,
        flag: FlagStatus | None = None,
        categories: list[str] | None = None,
        is_read: bool | None = None,
    ) -> None:
        """Change only the given fields."""
        if not self._path(message_id).exists():
            raise FileNotFoundError(message_id)
        entry = self._entry(message_id)
        if flag is not None:
            entry["flag"] = flag.value
        if categories is not None:
            entry["categories"] = list(categories)
        if is_read is not None:
            entry["isRead"] = is_read
        self._save_state()

    def move(self, message_id: str, folder_id: str) -> str:
        """Move the file; the new path is the new id."""
        source = self._path(message_id)
        target = unique_path(self._path(folder_id) / source.name)
        os.replace(source, target)
        new_id = self._id(target)
        self._state[new_id] = self._state.pop(message_id, self._entry(message_id))
        self._save_state()
        return new_id

    # the demo
    def clear(self) -> int:
        """Delete every mail and all state, so the mailbox is empty. Return how many mails were deleted."""
        mails = list((self.root / INBOX).rglob("*.eml"))
        for path in mails:
            path.unlink()
        self._state = {}
        self._save_state()
        return len(mails)

    def deliver(self, data: bytes, name: str) -> str:
        """Put a new mail into the Inbox, as a mail server would. Return its id."""
        target = unique_path(self.root / INBOX / sanitize_name(name))
        tmp = target.with_name("." + target.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)
        return self._id(target)

    # attachments
    def fetch_attachments(self, message: Message) -> list[Attachment]:
        """File attachments of the mail."""
        attachments: list[Attachment] = []
        for part in _parse(self._path(message.id)).iter_attachments():
            data = part.get_payload(decode=True)
            if isinstance(data, bytes):
                attachments.append(
                    Attachment(part.get_filename() or "attachment", part.get_content_type(), data)
                )
        return attachments

    def save_attachments(self, message: Message, target_dir: Path) -> list[Path]:
        """Save file attachments in a folder per message."""
        folder = message_folder(target_dir, message.received, message.subject)
        return write_attachments(folder, self.fetch_attachments(message))
