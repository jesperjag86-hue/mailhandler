import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from fakes import FakeMailbox, make_message
from mail_router.classifiers.keywords import KeywordClassifier
from mail_router.config import Settings
from mail_router.handlers import HANDLERS, HandlerContext
from mail_router.horizon import NEEDS_ROUTING
from mail_router.mailbox import Attachment, FlagStatus, Message
from mail_router.processor import FAILED, PROCESSING, Processor, RunStats, topic_slug
from mail_router.topics import Topic

NOW = datetime(2026, 1, 1, 13, 0, tzinfo=UTC)
PDF = b"%PDF-1.4 test"


class RecordingReporter:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def mail_arrived(self, message: Message) -> None:
        self.events.append(("arrived", message.subject))

    def mail_received(self, message: Message) -> None:
        self.events.append(("received", message.subject))

    def mail_routed(self, message: Message) -> None:
        self.events.append(("routed", message.subject))

    def mail_failed(self, message: Message, reason: str) -> None:
        self.events.append(("failed", reason))

    def flush(self) -> None:
        self.events.append(("flush", ""))


class FakeApps:
    def __init__(self, configured: tuple[str, ...] = ("HIRO", "HIPPO", "HORSE", "HARE")) -> None:
        self._configured = configured
        self.deliveries: list[tuple[str, list[str], dict[str, Any]]] = []
        self.down: set[str] = set()

    def configured(self, app: str) -> bool:
        return app in self._configured

    def check_reachable(self, apps: Any) -> None:
        from mail_router.apps import DeliveryError

        if self.down & set(apps):
            raise DeliveryError("down")

    def deliver(self, app: str, files: list[Attachment], note: dict[str, Any]) -> list[str]:
        self.deliveries.append((app, [f.name for f in files], note))
        return [f.name for f in files]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(attachment_dir=tmp_path / "attachments", batch_size=2)


@pytest.fixture
def mailbox() -> FakeMailbox:
    return FakeMailbox()


def make_processor(
    mailbox: FakeMailbox,
    settings: Settings,
    handlers: Any = None,
    reporter: Any = None,
    apps: Any = None,
) -> Processor:
    processor = Processor(
        mailbox,
        KeywordClassifier(),
        handlers or HANDLERS,
        settings,
        reporter=reporter,
        apps=apps,
        clock=lambda: NOW,
    )
    processor.setup()
    return processor


def updates_for(mailbox: FakeMailbox, message_id: str) -> list[dict[str, Any]]:
    return [kwargs for name, (mid, kwargs) in _updates(mailbox) if mid == message_id]


def _updates(mailbox: FakeMailbox) -> list[tuple[str, tuple[str, dict[str, Any]]]]:
    return [(name, args) for name, args in mailbox.calls if name == "update"]


def test_setup_creates_folders(mailbox: FakeMailbox, settings: Settings) -> None:
    processor = make_processor(mailbox, settings)
    paths = {mailbox.folder_path(fid) for fid in processor.folder_ids.values()}
    assert paths == {f"Inbox/Processed/{t.value}" for t in Topic}


def test_successful_message(mailbox: FakeMailbox, settings: Settings) -> None:
    mailbox.add(make_message("m1", "Invoice 12"))
    processor = make_processor(mailbox, settings)
    stats = processor.run_once()

    assert stats.handled == 1
    assert stats.failed == 0
    assert stats.per_topic == {"Invoice": 1}
    first, last = updates_for(mailbox, "m1")
    assert first["flag"] is FlagStatus.FLAGGED
    assert first["categories"] == [PROCESSING]
    assert last == {"flag": FlagStatus.COMPLETE, "categories": ["Invoice"], "is_read": True}
    stored = mailbox.stored("m1_moved")
    assert mailbox.folder_path(stored.folder_id) == "Inbox/Processed/Invoice"
    assert stored.is_read
    assert stored.flag is FlagStatus.COMPLETE


def test_user_categories_preserved_and_own_replaced(mailbox: FakeMailbox, settings: Settings) -> None:
    mailbox.add(make_message("m1", "Hello", categories=("Red", FAILED, "Invoice", "Customer")))
    make_processor(mailbox, settings).run_once()
    assert mailbox.stored("m1_moved").message.categories == ("Red", "Customer", "Other")


def test_handler_failure_keeps_message_flagged(mailbox: FakeMailbox, settings: Settings) -> None:
    def broken(ctx: HandlerContext) -> None:
        raise RuntimeError("boom")

    handlers = {**HANDLERS, Topic.INVOICE: broken}
    mailbox.add(make_message("m1", "Invoice", categories=("Blue",)))
    mailbox.add(make_message("m2", "Hello"))
    stats = make_processor(mailbox, settings, handlers).run_once()

    assert stats.handled == 1
    assert stats.failed == 1
    failed = mailbox.stored("m1")
    assert failed.folder_id == "inbox"
    assert failed.flag is FlagStatus.FLAGGED
    assert failed.message.categories == ("Blue", FAILED)
    assert "m2_moved" in mailbox.messages


def test_move_failure_counts_as_failed(mailbox: FakeMailbox, settings: Settings) -> None:
    mailbox.add(make_message("m1", "Hello"))
    mailbox.fail_move = True
    stats = make_processor(mailbox, settings).run_once()
    assert stats.failed == 1
    assert stats.handled == 0
    assert mailbox.stored("m1").message.categories == (FAILED,)


def test_final_update_failure_counts_as_failed(mailbox: FakeMailbox, settings: Settings) -> None:
    mailbox.add(make_message("m1", "Hello"))
    mailbox.fail_update_when = lambda kwargs: kwargs["is_read"] is True or kwargs["categories"] == [FAILED]
    stats = make_processor(mailbox, settings).run_once()
    assert stats.failed == 1


def test_first_update_failure_does_not_loop(mailbox: FakeMailbox, settings: Settings) -> None:
    mailbox.add(make_message("m1", "Hello"))
    mailbox.fail_update_when = lambda kwargs: True
    stats = make_processor(mailbox, settings).run_once()
    assert stats.failed == 1


def test_run_once_terminates_when_everything_fails(mailbox: FakeMailbox, settings: Settings) -> None:
    def broken(ctx: HandlerContext) -> None:
        raise ValueError("nope")

    for i in range(5):
        mailbox.add(make_message(f"m{i}", "Hello"))
    stats = make_processor(mailbox, settings, dict.fromkeys(Topic, broken)).run_once()
    assert stats.failed == 5
    assert all(s.flag is FlagStatus.FLAGGED for s in mailbox.messages.values())


def test_read_and_unread_picked_up_flagged_ignored(mailbox: FakeMailbox, settings: Settings) -> None:
    mailbox.add(make_message("read", "Hello"), is_read=True)
    mailbox.add(make_message("unread", "Hello"))
    mailbox.add(make_message("flagged", "Hello"), flag=FlagStatus.FLAGGED)
    stats = make_processor(mailbox, settings).run_once()
    assert stats.handled == 2
    assert "flagged" in mailbox.messages
    assert {"read_moved", "unread_moved"} <= set(mailbox.messages)


def test_recover_stale_resets_only_old_processing(mailbox: FakeMailbox, settings: Settings) -> None:
    old = NOW - timedelta(hours=2)
    young = NOW - timedelta(minutes=5)
    mailbox.add(make_message("old", categories=("Red", PROCESSING), received=old), flag=FlagStatus.FLAGGED)
    mailbox.add(make_message("young", categories=(PROCESSING,), received=young), flag=FlagStatus.FLAGGED)
    mailbox.add(make_message("failed", categories=(FAILED,), received=old), flag=FlagStatus.FLAGGED)
    processor = make_processor(mailbox, settings)

    assert processor.recover_stale() == 1
    assert mailbox.stored("old").flag is FlagStatus.NOT_FLAGGED
    assert mailbox.stored("old").message.categories == ("Red",)
    assert mailbox.stored("young").flag is FlagStatus.FLAGGED
    assert mailbox.stored("failed").flag is FlagStatus.FLAGGED


def test_local_fallback_saves_attachments(mailbox: FakeMailbox, settings: Settings) -> None:
    attachment = Attachment("inv:1.pdf", "application/pdf", PDF)
    mailbox.add(make_message("m1", "Invoice", has_attachments=True), attachments=[attachment])
    make_processor(mailbox, settings).run_once()
    saved = list((settings.attachment_dir / "invoice").rglob("*.pdf"))
    assert [p.name for p in saved] == ["inv_1.pdf"]


def test_topic_slug() -> None:
    assert [topic_slug(t) for t in Topic] == ["invoice", "new_policy", "compare_policy", "qa", "other"]


def test_stats_summary() -> None:
    stats = RunStats(handled=2, failed=1)
    stats.per_topic["Invoice"] = 2
    assert stats.summary() == "handled 2, failed 1, topics: Invoice: 2"


# Horizon integration


def test_invoice_handed_to_hiro_and_reported(mailbox: FakeMailbox, settings: Settings) -> None:
    pdfs = [Attachment("a.pdf", "application/pdf", PDF), Attachment("b.pdf", "application/pdf", PDF)]
    mailbox.add(make_message("m1", "Invoice", has_attachments=True), attachments=pdfs)
    reporter, apps = RecordingReporter(), FakeApps()
    stats = make_processor(mailbox, settings, reporter=reporter, apps=apps).run_once()

    assert stats.handled == 1
    assert [(app, names) for app, names, _ in apps.deliveries] == [("HIRO", ["a.pdf"]), ("HIRO", ["b.pdf"])]
    assert apps.deliveries[0][2]["mail_id"] == make_message("m1").mail_id
    # The card is made when the mail arrives and sent before the hand over, so the app can take it over.
    assert reporter.events[:4] == [("arrived", "Invoice"), ("flush", ""), ("received", "Invoice"), ("flush", "")]
    assert ("routed", "Invoice") in reporter.events


def test_compare_policy_goes_to_horse_old_first(mailbox: FakeMailbox, settings: Settings) -> None:
    pdfs = [
        Attachment("policy_2026.pdf", "application/pdf", PDF),
        Attachment("policy_2025.pdf", "application/pdf", PDF),
    ]
    mailbox.add(make_message("m1", "Renewal comparison", has_attachments=True), attachments=pdfs)
    apps = FakeApps()
    make_processor(mailbox, settings, apps=apps).run_once()
    assert [(a, n) for a, n, _ in apps.deliveries] == [("HORSE", ["policy_2025.pdf", "policy_2026.pdf"])]


def test_question_goes_to_hare_as_text(mailbox: FakeMailbox, settings: Settings) -> None:
    mailbox.add(make_message("m1", "Question", "Am I covered?", sender="ann@kunde.test"))
    apps = FakeApps()
    make_processor(mailbox, settings, apps=apps).run_once()
    app, names, _ = apps.deliveries[0]
    assert app == "HARE"
    assert names[0].startswith("question_ann_") and names[0].endswith(".txt")


def test_other_is_filed_and_reported_as_needs_routing(mailbox: FakeMailbox, settings: Settings) -> None:
    mailbox.add(make_message("m1", "Lunch"))
    reporter = RecordingReporter()
    stats = make_processor(mailbox, settings, reporter=reporter, apps=FakeApps()).run_once()
    assert stats.per_topic == {"Other": 1}
    assert ("failed", NEEDS_ROUTING) in reporter.events


def test_invoice_without_pdf_fails(mailbox: FakeMailbox, settings: Settings) -> None:
    mailbox.add(make_message("m1", "Invoice"))
    reporter = RecordingReporter()
    stats = make_processor(mailbox, settings, reporter=reporter, apps=FakeApps()).run_once()
    assert stats.failed == 1
    assert mailbox.stored("m1").message.categories == (FAILED,)
    failures = [reason for kind, reason in reporter.events if kind == "failed"]
    assert "no PDF attachment" in failures[0]


def test_app_down_fails_without_delivering(mailbox: FakeMailbox, settings: Settings) -> None:
    mailbox.add(make_message("m1", "Faktura"), attachments=[Attachment("a.pdf", "application/pdf", PDF)])
    apps = FakeApps()
    apps.down = {"HIRO"}
    stats = make_processor(mailbox, settings, apps=apps).run_once()
    assert stats.failed == 1
    assert apps.deliveries == []


def test_unconfigured_app_reported_for_a_person(mailbox: FakeMailbox, settings: Settings) -> None:
    mailbox.add(make_message("m1", "Ny police"))
    reporter = RecordingReporter()
    make_processor(mailbox, settings, reporter=reporter, apps=FakeApps(("HIRO",))).run_once()
    failures = [reason for kind, reason in reporter.events if kind == "failed"]
    assert "no inbox is configured for HIPPO" in failures[0]


def test_reporter_errors_do_not_stop_processing(mailbox: FakeMailbox, settings: Settings) -> None:
    class BrokenReporter(RecordingReporter):
        def flush(self) -> None:
            raise OSError("disk full")

    mailbox.add(make_message("m1", "Hello"))
    stats = make_processor(mailbox, settings, reporter=BrokenReporter()).run_once()
    assert stats.handled == 1


def test_run_forever_stops_on_event(mailbox: FakeMailbox, settings: Settings) -> None:
    processor = make_processor(mailbox, settings)
    mailbox.add(make_message("m1", "Hello"))
    original = processor.run_once

    def once_then_stop() -> RunStats:
        stats = original()
        processor.stop_event.set()
        return stats

    processor.run_once = once_then_stop  # type: ignore[method-assign]
    processor.run_forever(1)
    assert "m1_moved" in mailbox.messages


def test_run_forever_survives_a_failing_cycle(mailbox: FakeMailbox, settings: Settings) -> None:
    processor = make_processor(mailbox, settings)
    cycles: list[int] = []

    def failing() -> int:
        cycles.append(1)
        if len(cycles) > 1:
            processor.stop_event.set()
        raise ConnectionError("network")

    processor.recover_stale = failing  # type: ignore[method-assign]
    processor.run_forever(0)
    assert len(cycles) == 2


def test_new_mail_shows_in_mailbox_before_pickup(mailbox: FakeMailbox, tmp_path: Path) -> None:
    from dataclasses import replace as with_values

    settings = with_values(Settings(attachment_dir=tmp_path / "att"), pickup_seconds=0.3, processing_seconds=0.3)
    for number in (1, 2):
        mailbox.add(make_message(f"m{number}", f"Hello {number}"))
    reporter = RecordingReporter()
    processor = make_processor(mailbox, settings, reporter=reporter)
    started = time.monotonic()
    stats = processor.run_once()
    took = time.monotonic() - started
    assert stats.handled == 2
    kinds = [(kind, subject) for kind, subject in reporter.events if kind != "flush"]
    # Both cards are in Mailbox first; then the mails are picked up one by one.
    assert kinds[:3] == [("arrived", "Hello 1"), ("arrived", "Hello 2"), ("received", "Hello 1")]
    assert kinds.index(("received", "Hello 2")) > kinds.index(("received", "Hello 1"))
    assert took >= 0.9  # pickup once, then processing for each mail


def test_reset_during_processing_hands_nothing_over(mailbox: FakeMailbox, tmp_path: Path) -> None:
    from dataclasses import replace as with_values

    settings = with_values(Settings(attachment_dir=tmp_path / "att"), processing_seconds=5)
    pdfs = [Attachment("a.pdf", "application/pdf", PDF)]
    mailbox.add(make_message("m1", "Invoice", has_attachments=True), attachments=pdfs)
    apps = FakeApps()
    processor = make_processor(mailbox, settings, apps=apps)
    threading.Timer(0.2, processor.interrupt.set).start()
    stats = processor.run_once()
    assert apps.deliveries == []
    assert stats.handled == 0
