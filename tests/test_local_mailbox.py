from datetime import UTC, datetime
from pathlib import Path

import pytest

from mail_router.local_mailbox import LocalMailbox, html_to_text
from mail_router.mailbox import FlagStatus
from mail_router.samples import SAMPLES, Sample, build_eml, write_samples


@pytest.fixture
def box(tmp_path: Path) -> LocalMailbox:
    write_samples(tmp_path / "Inbox", SAMPLES[:3])
    return LocalMailbox(tmp_path)


def test_reads_outlook_eml(box: LocalMailbox) -> None:
    messages = box.fetch_unflagged(10)
    assert [m.subject for m in messages] == ["Faktura 2026-1042", "Documents for your records", "Rechnung RE-5521"]
    first = messages[0]
    assert first.sender == "faktura@nordlys.test"
    assert first.to == "ai@company.test"
    assert first.has_attachments
    assert "Hermed faktura" in first.body_text
    assert first.internet_message_id.startswith("<")
    assert first.received.tzinfo is not None
    assert box.fetch_unflagged(1) == messages[:1]


def test_flag_categories_and_move(box: LocalMailbox) -> None:
    message = box.fetch_unflagged(1)[0]
    box.update(message.id, flag=FlagStatus.FLAGGED, categories=["Red", "Processing"])
    assert box.fetch_flagged_with_category("Processing", 10)[0].categories == ("Red", "Processing")
    assert len(box.fetch_unflagged(10)) == 2

    folder = box.ensure_folder("Invoice", box.ensure_folder("Processed", None))
    assert folder == "Inbox/Processed/Invoice"
    box.update(message.id, is_read=True, flag=FlagStatus.COMPLETE)
    new_id = box.move(message.id, folder)
    assert new_id.startswith("Inbox/Processed/Invoice/")
    assert box.flag_of(new_id) is FlagStatus.COMPLETE
    assert box.is_read(new_id)

    # State survives a restart.
    again = LocalMailbox(box.root)
    assert again.flag_of(new_id) is FlagStatus.COMPLETE
    assert again.load(new_id).categories == ("Red", "Processing")


def test_attachments(box: LocalMailbox, tmp_path: Path) -> None:
    message = box.fetch_unflagged(1)[0]
    attachments = box.fetch_attachments(message)
    assert [a.name for a in attachments] == ["Faktura_2026-1042.pdf"]
    assert attachments[0].data.startswith(b"%PDF")
    saved = box.save_attachments(message, tmp_path / "saved")
    assert saved[0].read_bytes() == attachments[0].data


def test_html_only_and_bad_files(tmp_path: Path) -> None:
    inbox = tmp_path / "Inbox"
    inbox.mkdir()
    (inbox / "html.eml").write_text(
        "From: a@b.c\nSubject: Hi\nContent-Type: text/html\n\n<p>Hello <b>there</b></p>\n", encoding="utf8"
    )
    box = LocalMailbox(tmp_path)
    assert box.fetch_unflagged(5)[0].body_text == "Hello there"
    assert html_to_text("<div>a</div><div>b</div>") == "a b"


def test_unknown_message_and_escape(box: LocalMailbox) -> None:
    with pytest.raises(FileNotFoundError):
        box.update("Inbox/missing.eml", is_read=True)
    with pytest.raises(ValueError, match="outside"):
        box.ensure_folder("x", "../..")


def test_unreadable_state_starts_empty(tmp_path: Path) -> None:
    (tmp_path / "state.json").write_text("{broken")
    assert LocalMailbox(tmp_path).fetch_unflagged(5) == []


def test_build_eml_headers() -> None:
    raw = build_eml(Sample("x", "Other", "A", "a@b.c", "Subj", "Body", "nl-NL"), datetime(2026, 1, 1, tzinfo=UTC))
    text = raw.decode()
    for header in ("Thread-Topic: Subj", "Thread-Index:", "X-MS-Exchange-Organization-SCL: 1",
                   "Content-Language: nl-NL", "X-Expected-Topic: Other", "text/html"):
        assert header in text
