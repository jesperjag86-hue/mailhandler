"""Compare policy handler: the two policy PDFs go to HORSE as one task."""

from mail_router.apps import policy_pair
from mail_router.handlers.context import HandlerContext, app_enabled, hand_over, save_locally


def handle(ctx: HandlerContext) -> None:
    """Hand the old and new policy to HORSE, or save them locally when HORSE is not configured."""
    if app_enabled(ctx, "HORSE"):
        hand_over(ctx, "HORSE", [policy_pair(ctx.mailbox.fetch_attachments(ctx.message))])
    else:
        # TODO: compare with the old policy.
        save_locally(ctx, "Compare policy")
