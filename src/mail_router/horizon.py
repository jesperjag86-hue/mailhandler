"""Reports each mail to the Horizon task board as a MAIL task.

The card for a mail follows Horizon's mail handler contract:
RECEIVED, then PROCESSING when the router picks it up. When the mail is
routed, the AI app that receives the files takes the card over (it sends
mailTask "mail-<mail_id>"), so the router sends nothing more. When the mail
cannot be routed or the handler fails, the card goes to FAILED with the reason.

Every call is first written to a small outbox file and then sent in order.
If Horizon is down the router keeps working and the calls are sent later.
"""

import json
import logging
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

import requests

from mail_router.mailbox import Message

log = logging.getLogger(__name__)

TIMEOUT_SECONDS = 15
BACKOFF_SECONDS = (5, 15, 30, 60)
MAX_TEXT = 10000
MAX_TITLE = 300

NEEDS_ROUTING = (
    "The mail router could not tell which AI app this mail is for. "
    "Open it in Outlook and forward it to the right app by hand."
)


def external_id(message: Message) -> str:
    """The Horizon task id of a mail."""
    return f"mail-{message.mail_id}"


@dataclass
class OutboxEntry:
    """One pending call to Horizon."""

    method: str
    path: str
    body: dict[str, Any]
    task: str
    attempts: int = 0
    next_attempt_at: str | None = None


class Reporter(Protocol):
    """What the processor needs to report mails to Horizon."""

    def mail_arrived(self, message: Message) -> None:
        """The mail is in the Inbox: card in Mailbox."""
        ...

    def mail_received(self, message: Message) -> None:
        """The mail was picked up: card in Mailbox, then Processing."""
        ...

    def mail_routed(self, message: Message) -> None:
        """The files reached an AI app, which takes the card over."""
        ...

    def mail_failed(self, message: Message, reason: str) -> None:
        """The mail needs a person: card in Failure with the reason."""
        ...

    def flush(self) -> None:
        """Send pending calls now."""
        ...


class NullReporter:
    """Used when Horizon is not configured."""

    def mail_arrived(self, message: Message) -> None:
        """Do nothing."""

    def mail_received(self, message: Message) -> None:
        """Do nothing."""

    def mail_routed(self, message: Message) -> None:
        """Do nothing."""

    def mail_failed(self, message: Message, reason: str) -> None:
        """Do nothing."""

    def flush(self) -> None:
        """Do nothing."""


class Outbox:
    """Ordered list of pending calls, persisted as JSON."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.entries: list[OutboxEntry] = self._load()

    def _load(self) -> list[OutboxEntry]:
        entries: list[OutboxEntry] = []
        if self._path.exists():
            try:
                raw = json.loads(self._path.read_text(encoding="utf8"))
                entries = [OutboxEntry(**item) for item in raw]
            except (OSError, ValueError, TypeError):
                log.exception("Horizon outbox %s is unreadable, starting empty", self._path)
        return entries

    def save(self) -> None:
        """Write the outbox atomically."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(self._path.name + ".tmp")
        tmp.write_text(json.dumps([asdict(e) for e in self.entries], indent=1), encoding="utf8")
        os.replace(tmp, self._path)

    def add(self, entry: OutboxEntry) -> None:
        """Append a call and persist."""
        self.entries.append(entry)
        self.save()

    def clear(self) -> None:
        """Forget every pending call."""
        self.entries = []
        self.save()

    def drop_task(self, task: str) -> int:
        """Remove every pending call for one task and return how many were removed."""
        before = len(self.entries)
        self.entries = [e for e in self.entries if e.task != task]
        removed = before - len(self.entries)
        if removed:
            self.save()
        return removed


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class HorizonReporter:
    """Sends MAIL task updates to Horizon through a persistent outbox."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        outbox_path: Path,
        session: requests.Session | None = None,
        clock: Any = None,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._api_key = api_key
        self._session = session or requests.Session()
        self._now = clock or (lambda: datetime.now(UTC))
        self.outbox = Outbox(outbox_path)
        self._arrived: set[str] = set()

    # the calls
    def mail_arrived(self, message: Message) -> None:
        """Create or reset the card for a mail, in Mailbox."""
        task = external_id(message)
        body: dict[str, Any] = {
            "externalId": task,
            "title": _clip(message.subject or "(no subject)", MAX_TITLE),
            "description": _clip(f"Mail from {message.sender} received in Outlook.", MAX_TEXT),
            "status": "RECEIVED",
        }
        self.outbox.add(OutboxEntry("POST", "/api/v1/tasks", body, task))
        self._arrived.add(task)

    def mail_received(self, message: Message) -> None:
        """Move the card to Processing, creating it first if the mail was not reported yet."""
        task = external_id(message)
        if task not in self._arrived:
            self.mail_arrived(message)
        self._arrived.discard(task)
        self.outbox.add(OutboxEntry("PATCH", self._task_path(task), {"status": "PROCESSING"}, task))

    def mail_routed(self, message: Message) -> None:
        """Forget unsent calls for a routed mail.

        If they were never sent, the AI app has created its own card already and
        sending them now would leave a stray card in the Mailbox column.
        """
        removed = self.outbox.drop_task(external_id(message))
        if removed:
            log.info("Dropped %d unsent Horizon calls for routed mail %s", removed, message.mail_id)

    def mail_failed(self, message: Message, reason: str) -> None:
        """Move the card to Failure with the reason."""
        task = external_id(message)
        body = {"status": "FAILED", "result": _clip(reason, MAX_TEXT)}
        self.outbox.add(OutboxEntry("PATCH", self._task_path(task), body, task))

    def reset(self) -> None:
        """Forget every pending call and arrived mail, for a demo reset."""
        self.outbox.clear()
        self._arrived.clear()

    # sending
    def flush(self) -> None:
        """Send pending calls in order, stopping at the first one that must wait."""
        now = self._now()
        keep_going = True
        while keep_going and self.outbox.entries:
            entry = self.outbox.entries[0]
            due = entry.next_attempt_at is None or datetime.fromisoformat(entry.next_attempt_at) <= now
            if due:
                keep_going = self._send(entry, now)
            else:
                keep_going = False
        self.outbox.save()

    def _send(self, entry: OutboxEntry, now: datetime) -> bool:
        """Send one entry. Return True when it left the outbox."""
        entry.attempts += 1
        status = 0
        text = ""
        try:
            response = self._session.request(
                entry.method,
                self._base + entry.path,
                json=entry.body,
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=TIMEOUT_SECONDS,
            )
            status = response.status_code
            text = response.text[:300]
        except requests.RequestException as exc:
            text = type(exc).__name__

        done = False
        if 200 <= status < 300 or (status == 409 and entry.body.get("status") == "DONE"):
            done = True
        elif status == 0 or status in (401, 408, 429) or status >= 500:
            wait = BACKOFF_SECONDS[min(entry.attempts, len(BACKOFF_SECONDS)) - 1]
            entry.next_attempt_at = (now + timedelta(seconds=wait)).isoformat()
            log.warning(
                "Horizon call %s %s failed (%s %s), retrying in %ss",
                entry.method, entry.path, status or "network", text, wait,
            )
        else:
            # 400, 404 and other 409: the same call can never succeed.
            log.error("Horizon refused %s %s: HTTP %s %s", entry.method, entry.path, status, text)
            done = True
        if done:
            self.outbox.entries.pop(0)
        return done

    @staticmethod
    def _task_path(task: str) -> str:
        return f"/api/v1/tasks/{quote(task, safe='')}"


def build_reporter(settings: Any) -> Reporter:
    """HorizonReporter when HORIZON_URL and HORIZON_API_KEY are set, else NullReporter."""
    reporter: Reporter
    if settings.horizon_enabled:
        reporter = HorizonReporter(settings.horizon_url, settings.horizon_api_key, settings.outbox_path)
    else:
        reporter = NullReporter()
    return reporter
