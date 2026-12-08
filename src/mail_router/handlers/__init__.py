"""Handler registry: one handler per topic."""

from mail_router.handlers import compare_policy, invoice, new_policy, other, qa
from mail_router.handlers.context import Handler, HandlerContext
from mail_router.topics import Topic

HANDLERS: dict[Topic, Handler] = {
    Topic.INVOICE: invoice.handle,
    Topic.NEW_POLICY: new_policy.handle,
    Topic.COMPARE_POLICY: compare_policy.handle,
    Topic.QA: qa.handle,
    Topic.OTHER: other.handle,
}

# Every topic must have a handler.
_missing = set(Topic) - set(HANDLERS)
assert not _missing, f"Topics without handler: {_missing}"

# Which Horizon app each topic is handed to. Other has none: it needs a person.
TOPIC_APP: dict[Topic, str] = {
    Topic.INVOICE: "HIRO",
    Topic.NEW_POLICY: "HIPPO",
    Topic.COMPARE_POLICY: "HORSE",
    Topic.QA: "HARE",
}

__all__ = ["HANDLERS", "TOPIC_APP", "Handler", "HandlerContext"]
