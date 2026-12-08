"""Context passed to every handler, and the shared hand over logic."""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from mail_router.apps import AppInboxes, mail_note
from mail_router.config import Settings
from mail_router.mailbox import Attachment, Mailbox, Message

log = logging.getLogger(__name__)


@dataclass
class HandlerContext:
    """Everything a handler may use. Handlers record app deliveries in delivered_to."""

    message: Message
    mailbox: Mailbox
    settings: Settings
    attachment_dir: Path
    apps: AppInboxes | None = None
    delivered_to: list[str] = field(default_factory=list)


Handler = Callable[[HandlerContext], None]


def app_enabled(ctx: HandlerContext, app: str) -> bool:
    """True when this mail should be handed to the Horizon app."""
    return ctx.apps is not None and ctx.apps.configured(app)


def hand_over(ctx: HandlerContext, app: str, deliveries: list[list[Attachment]]) -> None:
    """Hand every delivery to the app, checking first that it is reachable."""
    if ctx.apps is None:
        raise RuntimeError("No app inboxes configured")
    if not deliveries:
        raise ValueError(f"Nothing to hand to {app}: the mail has no PDF attachment")
    ctx.apps.check_reachable([app])
    note = mail_note(ctx.message)
    for files in deliveries:
        ctx.apps.deliver(app, files, note)
        ctx.delivered_to.append(app)


def save_locally(ctx: HandlerContext, topic_label: str) -> None:
    """Fallback when no app inbox is configured: keep the attachments on disk."""
    saved = ctx.mailbox.save_attachments(ctx.message, ctx.attachment_dir) if ctx.message.has_attachments else []
    log.info("%s %r from %s: saved %d attachments", topic_label, ctx.message.subject, ctx.message.sender, len(saved))
