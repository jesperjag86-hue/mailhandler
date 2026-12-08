"""Invoice handler: each PDF goes to HIRO as its own task."""

from mail_router.apps import single_pdfs
from mail_router.handlers.context import HandlerContext, app_enabled, hand_over, save_locally


def handle(ctx: HandlerContext) -> None:
    """Hand invoice PDFs to HIRO, or save them locally when HIRO is not configured."""
    if app_enabled(ctx, "HIRO"):
        hand_over(ctx, "HIRO", single_pdfs(ctx.mailbox.fetch_attachments(ctx.message)))
    else:
        # TODO: extract invoice number, amount and due date.
        save_locally(ctx, "Invoice")
