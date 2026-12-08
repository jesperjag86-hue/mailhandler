"""New policy handler: each PDF goes to HIPPO as its own task."""

from mail_router.apps import single_pdfs
from mail_router.handlers.context import HandlerContext, app_enabled, hand_over, save_locally


def handle(ctx: HandlerContext) -> None:
    """Hand policy PDFs to HIPPO, or save them locally when HIPPO is not configured."""
    if app_enabled(ctx, "HIPPO"):
        hand_over(ctx, "HIPPO", single_pdfs(ctx.mailbox.fetch_attachments(ctx.message)))
    else:
        # TODO: parse and store the policy.
        save_locally(ctx, "New policy")
