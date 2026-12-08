"""Q&A handler: the mail itself goes to HARE as a text file."""

import logging

from mail_router.apps import question_text
from mail_router.handlers.context import HandlerContext, app_enabled, hand_over

log = logging.getLogger(__name__)


def handle(ctx: HandlerContext) -> None:
    """Hand the question to HARE, or just log it when HARE is not configured."""
    if app_enabled(ctx, "HARE"):
        hand_over(ctx, "HARE", [[question_text(ctx.message)]])
    else:
        # TODO: answer the question.
        log.info("Question %r from %s", ctx.message.subject, ctx.message.sender)
