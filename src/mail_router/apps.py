"""Hands files to the Horizon AI apps (HIRO, HIPPO, HORSE, HARE) over HTTP.

Each app has POST /inbox, protected by INBOX_TOKEN. The body is a multipart
form with one or more "files" parts and a "note" part: JSON that says which
mail the files came from. The apps refuse files without a note carrying a
mail_id. Each delivery becomes one task in the app; HORSE takes two PDFs
(old first) as one task.
"""

import json
import logging
import re
from collections.abc import Iterable
from pathlib import PurePath
from typing import Any

import requests

from mail_router.mailbox import Attachment, Message

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 30
HEALTH_TIMEOUT_SECONDS = 5
MAX_PDF_BYTES = 30 * 1024 * 1024
TOPIC_APPS = ("HIRO", "HIPPO", "HORSE", "HARE")


class DeliveryError(Exception):
    """An AI app could not be reached or refused the files."""


def is_pdf(attachment: Attachment) -> bool:
    """True for a real PDF within the size limit the apps accept."""
    named_pdf = attachment.name.lower().endswith(".pdf") or attachment.content_type == "application/pdf"
    return named_pdf and attachment.data.startswith(b"%PDF") and len(attachment.data) <= MAX_PDF_BYTES


def pdf_attachments(attachments: Iterable[Attachment]) -> list[Attachment]:
    """Only the attachments the apps can read."""
    return [a for a in attachments if is_pdf(a)]


def _pdf_name(attachment: Attachment) -> Attachment:
    """Make sure the name ends in .pdf, since the apps check names."""
    name = attachment.name if attachment.name.lower().endswith(".pdf") else attachment.name + ".pdf"
    return Attachment(name, "application/pdf", attachment.data)


_OLD = re.compile(r"(^|[_\s.])(old|gammel|oud|alt)([_\s.]|$)")
_NEW = re.compile(r"(^|[_\s.])(new|ny|nieuw|neu)([_\s.]|$)")


def old_first(pair: list[Attachment]) -> list[Attachment]:
    """Order two policy PDFs old first, the same rule HORSE uses.

    If one name says old and the other new, that decides; otherwise the name that
    sorts first is the old one, so policy_2025.pdf comes before policy_2026.pdf.
    """

    def rank(attachment: Attachment) -> int:
        stem = PurePath(attachment.name).stem.lower()
        value = 2
        if _OLD.search(stem):
            value = 0
        elif _NEW.search(stem):
            value = 1
        return value

    by_name = sorted(pair, key=lambda a: a.name.lower())
    ranked = sorted(pair, key=lambda a: (rank(a), a.name.lower()))
    ordered = ranked if {rank(a) for a in pair} == {0, 1} else by_name
    return ordered


def question_text(message: Message) -> Attachment:
    """A customer question goes to HARE as the mail itself, in plain text."""
    text = "\n".join(
        [
            f"From: {message.sender}",
            f"To: {message.to}",
            f"Date: {message.received.isoformat()}",
            f"Subject: {message.subject}",
            "",
            message.body_text,
        ]
    )
    slug = re.sub(r"[^a-z0-9]+", "_", message.sender.split("@")[0].lower()).strip("_") or "customer"
    return Attachment(f"question_{slug}_{message.mail_id[:6]}.txt", "text/plain", text.encode("utf8"))


def mail_note(message: Message) -> dict[str, Any]:
    """The note that travels with every delivery, linking it to its mail."""
    note: dict[str, Any] = {
        "mail_id": message.mail_id,
        "from": message.sender,
        "subject": message.subject,
        "received_at": message.received.isoformat(timespec="seconds"),
    }
    return note


class AppInboxes:
    """HTTP client for the AI apps' POST /inbox."""

    def __init__(
        self,
        inboxes: dict[str, str],
        token: str | None,
        session: requests.Session | None = None,
    ) -> None:
        self._inboxes = dict(inboxes)
        self._token = token or ""
        self._session = session or requests.Session()

    def configured(self, app: str) -> bool:
        """True when an inbox URL is set for the app."""
        return app in self._inboxes

    def check_reachable(self, apps: Iterable[str]) -> None:
        """Raise DeliveryError unless every app answers its health check.

        Checked before anything is handed over, so a mail is never half delivered.
        """
        down: list[str] = []
        for app in sorted(set(apps)):
            url = self._inboxes[app].rstrip("/").removesuffix("/inbox") + "/health"
            try:
                ok = self._session.get(url, timeout=HEALTH_TIMEOUT_SECONDS).status_code == 200
            except requests.RequestException:
                ok = False
            if not ok:
                down.append(app)
        if down:
            raise DeliveryError(f"Not reachable: {', '.join(down)}")

    def deliver(self, app: str, files: list[Attachment], note: dict[str, Any]) -> list[str]:
        """Post files with their note to one app. Return the names the app placed."""
        url = self._inboxes[app]
        parts: list[tuple[str, tuple[str | None, bytes | str, str]]] = [
            ("files", (f.name, f.data, f.content_type)) for f in files
        ]
        parts.append(("note", (None, json.dumps(note), "application/json")))
        try:
            response = self._session.post(
                url,
                files=parts,
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            raise DeliveryError(f"{app} could not be reached ({type(exc).__name__})") from exc
        if response.status_code >= 300:
            raise DeliveryError(f"{app} refused the files: HTTP {response.status_code} {response.text[:200]}")
        placed = [str(name) for name in response.json().get("placed", [])]
        log.info("Handed %s to %s", ", ".join(f.name for f in files), app)
        return placed


def single_pdfs(attachments: Iterable[Attachment]) -> list[list[Attachment]]:
    """One delivery per PDF, for HIRO and HIPPO."""
    return [[_pdf_name(a)] for a in pdf_attachments(attachments)]


def policy_pair(attachments: Iterable[Attachment]) -> list[Attachment]:
    """The two PDFs HORSE compares, old first. Raises ValueError otherwise."""
    pdfs = [_pdf_name(a) for a in pdf_attachments(attachments)]
    if len(pdfs) != 2:
        raise ValueError(f"Compare policy needs exactly two PDF attachments, found {len(pdfs)}")
    return old_first(pdfs)
