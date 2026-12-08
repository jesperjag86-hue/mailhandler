"""Other handler: nothing to hand over; Horizon shows it as needs routing."""

import logging

from mail_router.handlers.context import HandlerContext

log = logging.getLogger(__name__)


def handle(ctx: HandlerContext) -> None:
    """Log the mail. The processor reports it to Horizon as needing a person."""
    log.info("Other mail %r from %s", ctx.message.subject, ctx.message.sender)
