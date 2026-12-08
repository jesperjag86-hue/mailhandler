"""Core loop: flag, classify, handle, file, and report to Horizon."""

import logging
import re
import signal
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from types import FrameType

from mail_router.apps import AppInboxes
from mail_router.classifiers import Classifier
from mail_router.config import Settings
from mail_router.handlers import TOPIC_APP, Handler, HandlerContext
from mail_router.horizon import NEEDS_ROUTING, NullReporter, Reporter
from mail_router.mailbox import FlagStatus, Mailbox, Message
from mail_router.topics import Topic, topic_names

log = logging.getLogger(__name__)

PROCESSING = "Processing"
FAILED = "Failed"
OWN_CATEGORIES = frozenset([PROCESSING, FAILED, *topic_names()])
MAX_PER_RUN = 1000


@dataclass
class RunStats:
    """Counts for one run."""

    handled: int = 0
    failed: int = 0
    per_topic: Counter[str] = field(default_factory=Counter)

    def summary(self) -> str:
        """One line summary for the log."""
        topics = ", ".join(f"{k}: {v}" for k, v in sorted(self.per_topic.items())) or "none"
        return f"handled {self.handled}, failed {self.failed}, topics: {topics}"


def user_categories(message: Message) -> list[str]:
    """Categories set by a person, without the ones this service manages."""
    return [c for c in message.categories if c not in OWN_CATEGORIES]


def topic_slug(topic: Topic) -> str:
    """Folder friendly name for a topic, for example new_policy."""
    return re.sub(r"[^a-z0-9]+", "_", topic.value.lower().replace("&", "")).strip("_")


class Processor:
    """Processes Inbox messages one by one."""

    def __init__(
        self,
        mailbox: Mailbox,
        classifier: Classifier,
        handlers: dict[Topic, Handler],
        settings: Settings,
        *,
        reporter: Reporter | None = None,
        apps: AppInboxes | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.mailbox = mailbox
        self.classifier = classifier
        self.handlers = handlers
        self.settings = settings
        self.reporter: Reporter = reporter or NullReporter()
        self.apps = apps
        self._now = clock or (lambda: datetime.now(UTC))
        self.folder_ids: dict[Topic, str] = {}
        self.stop_event = threading.Event()
        # For the demo controls: held while one mail is processed, so a reset never
        # changes the mailbox under a mail in progress.
        self.lock = threading.RLock()
        self.paused = threading.Event()
        self.interrupt = threading.Event()  # set by a reset: the current run stops
        self.wake_event = threading.Event()
        # When each Inbox mail was first seen (time.monotonic), by mail id.
        self.arrived: dict[str, float] = {}

    def wake(self) -> None:
        """End the pause between runs now, for example after new mail arrived."""
        self.wake_event.set()

    def _should_stop(self) -> bool:
        return self.stop_event.is_set() or self.paused.is_set() or self.interrupt.is_set()

    def announce_new(self) -> int:
        """Report every new Inbox mail to Horizon, so its card shows in Mailbox. Return how many."""
        with self.lock:
            new = [m for m in self.mailbox.fetch_unflagged(MAX_PER_RUN) if m.mail_id not in self.arrived]
            for message in new:
                self.arrived[message.mail_id] = time.monotonic()
                self._report(partial(self.reporter.mail_arrived, message))
            if new:
                self._report(self.reporter.flush)
        return len(new)

    def _hold(self, seconds: float) -> None:
        """Wait, reporting mail that arrives meanwhile. A reset or stop ends the wait."""
        deadline = time.monotonic() + seconds
        remaining = seconds
        while remaining > 0 and not self.stop_event.is_set() and not self.interrupt.is_set():
            self.interrupt.wait(min(0.5, remaining))
            self.announce_new()
            remaining = deadline - time.monotonic()

    def setup(self) -> None:
        """Make sure the target folder and one subfolder per topic exist."""
        parent = self.mailbox.ensure_folder(self.settings.target_folder, None)
        self.folder_ids = {topic: self.mailbox.ensure_folder(topic.value, parent) for topic in Topic}

    # one message
    def process_message(self, message: Message) -> bool:
        """Process one message. Return True when it was handled and filed."""
        return self._process(message) is not None

    def _process(self, message: Message) -> Topic | None:
        """Process one message. Return its topic when it was handled and filed."""
        user = user_categories(message)
        self.mailbox.update(message.id, flag=FlagStatus.FLAGGED, categories=[*user, PROCESSING])
        log.info("Processing %r from %s", message.subject, message.sender)
        self._report(lambda: self.reporter.mail_received(message))
        # Send the card now, so it exists before an AI app takes it over.
        self._report(self.reporter.flush)
        started = time.monotonic()

        topic: Topic | None = None
        ctx: HandlerContext | None = None
        failure = ""
        abandoned = False
        try:
            topic = self.classifier.classify(message)
            log.info("Classified %r as %s", message.subject, topic.value)
            ctx = HandlerContext(
                message=message,
                mailbox=self.mailbox,
                settings=self.settings,
                attachment_dir=self.settings.attachment_dir / topic_slug(topic),
                apps=self.apps,
            )
            self._hold(self.settings.processing_seconds - (time.monotonic() - started))
            # A demo reset during the wait: the mail is being deleted, so hand nothing over.
            abandoned = self.interrupt.is_set()
            if not abandoned:
                self.handlers[topic](ctx)
        except Exception as exc:
            log.exception("Handler failed for %r", message.subject)
            failure = f"{type(exc).__name__}: {exc}"

        filed = False
        if abandoned:
            log.info("Left %r unrouted because of a reset", message.subject)
        elif topic is not None and ctx is not None and not failure:
            self._report_handled(message, topic, ctx)
            filed = self._file(message, user, topic)
        else:
            self._mark_failed(message, user)
            self._report(lambda: self.reporter.mail_failed(message, f"The mail router failed: {failure}"))
        self._report(self.reporter.flush)
        self.arrived.pop(message.mail_id, None)
        return topic if filed else None

    def _report_handled(self, message: Message, topic: Topic, ctx: HandlerContext) -> None:
        if ctx.delivered_to:
            self._report(lambda: self.reporter.mail_routed(message))
        elif topic is Topic.OTHER:
            self._report(lambda: self.reporter.mail_failed(message, NEEDS_ROUTING))
        else:
            app = TOPIC_APP.get(topic, "an AI app")
            reason = (
                f"Classified as {topic.value}, but no inbox is configured for {app}. "
                f"Open the mail in Outlook and hand it to {app} by hand."
            )
            self._report(lambda: self.reporter.mail_failed(message, reason))

    def _file(self, message: Message, user: list[str], topic: Topic) -> bool:
        """Mark done and move to the topic folder. Return False if that fails."""
        filed = False
        try:
            self.mailbox.update(
                message.id,
                is_read=True,
                flag=FlagStatus.COMPLETE,
                categories=[*user, topic.value],
            )
            self.mailbox.move(message.id, self.folder_ids[topic])
            filed = True
            log.info("Filed %r in %s/%s", message.subject, self.settings.target_folder, topic.value)
        except Exception:
            log.exception("Filing %r failed after it was handled", message.subject)
            self._mark_failed(message, user)
        return filed

    def _mark_failed(self, message: Message, user: list[str]) -> None:
        try:
            self.mailbox.update(message.id, flag=FlagStatus.FLAGGED, categories=[*user, FAILED])
        except Exception:
            log.exception("Could not mark %r as failed", message.subject)

    def _report(self, call: Callable[[], None]) -> None:
        """Horizon reporting must never stop mail processing."""
        try:
            call()
        except Exception:
            log.exception("Reporting to Horizon failed")

    # runs
    def run_once(self) -> RunStats:
        """Process unflagged Inbox mail until none is left."""
        self.interrupt.clear()  # a reset before this run is done; only one during it stops it
        stats = RunStats()
        seen: set[str] = set()
        more = True
        while more and not self._should_stop():
            with self.lock:
                batch = [m for m in self.mailbox.fetch_unflagged(self.settings.batch_size) if m.id not in seen]
            more = bool(batch)
            for message in batch:
                self.announce_new()
                arrived = self.arrived.get(message.mail_id, time.monotonic())
                self._hold(arrived + self.settings.pickup_seconds - time.monotonic())
                with self.lock:
                    stop = self._should_stop() or len(seen) >= MAX_PER_RUN
                    if not stop:
                        seen.add(message.id)
                        ok = self._process_safely(message, stats)
                        stats.handled += int(ok)
                        stats.failed += int(not ok)
                if stop:
                    more = False
                    break
        if len(seen) >= MAX_PER_RUN:
            log.warning("Stopped after %d messages, the rest waits for the next run", MAX_PER_RUN)
        log.info("Run finished: %s", stats.summary())
        return stats

    def _process_safely(self, message: Message, stats: RunStats) -> bool:
        topic: Topic | None = None
        try:
            topic = self._process(message)
        except Exception:
            log.exception("Could not process %r", message.subject)
        if topic is not None:
            stats.per_topic[topic.value] += 1
        return topic is not None

    def recover_stale(self) -> int:
        """Reset messages left flagged with Processing after a crash. Return how many."""
        cutoff = self._now() - timedelta(minutes=self.settings.stale_minutes)
        reset = 0
        progress = True
        while progress:
            batch = self.mailbox.fetch_flagged_with_category(PROCESSING, self.settings.batch_size)
            stale = [m for m in batch if m.received < cutoff]
            for message in stale:
                log.warning("Resetting stale message %r from %s", message.subject, message.sender)
                self.mailbox.update(
                    message.id,
                    flag=FlagStatus.NOT_FLAGGED,
                    categories=user_categories(message),
                )
                reset += 1
            progress = bool(stale)
        return reset

    def run_forever(self, poll_seconds: int) -> None:
        """Poll until Ctrl+C, finishing the current message first."""
        previous = signal.getsignal(signal.SIGINT)

        def on_interrupt(signum: int, frame: FrameType | None) -> None:
            log.info("Stopping after the current message")
            self.stop_event.set()
            self.wake_event.set()

        signal.signal(signal.SIGINT, on_interrupt)
        try:
            self.setup()
            while not self.stop_event.is_set():
                if not self.paused.is_set():
                    try:
                        with self.lock:
                            self.recover_stale()
                        self.run_once()
                    except Exception:
                        log.exception("Cycle failed, trying again after the pause")
                if not self.stop_event.is_set():
                    self.wake_event.wait(poll_seconds)
                self.wake_event.clear()
        finally:
            signal.signal(signal.SIGINT, previous)
        log.info("Stopped")
