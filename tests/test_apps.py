import json

import pytest
import requests
import responses

from fakes import make_message
from mail_router.apps import (
    AppInboxes,
    DeliveryError,
    is_pdf,
    mail_note,
    old_first,
    policy_pair,
    question_text,
    single_pdfs,
)
from mail_router.mailbox import Attachment

PDF = b"%PDF-1.7 data"
HIRO = "http://hiro.test/inbox"


def pdf(name: str) -> Attachment:
    return Attachment(name, "application/pdf", PDF)


@pytest.fixture
def apps() -> AppInboxes:
    return AppInboxes({"HIRO": HIRO}, "secret")


@responses.activate
def test_deliver_posts_files_and_note(apps: AppInboxes) -> None:
    responses.post(HIRO, json={"ok": True, "placed": ["a.pdf"]})
    note = mail_note(make_message("m1", "Invoice"))
    assert apps.deliver("HIRO", [pdf("a.pdf")], note) == ["a.pdf"]

    request = responses.calls[0].request
    assert request.headers["Authorization"] == "Bearer secret"
    assert request.headers["Content-Type"].startswith("multipart/form-data")
    raw = request.body if isinstance(request.body, bytes) else str(request.body).encode()
    assert b'name="files"; filename="a.pdf"' in raw
    assert b'name="note"' in raw
    assert json.dumps(note).encode() in raw


@responses.activate
def test_deliver_refused(apps: AppInboxes) -> None:
    responses.post(HIRO, status=400, json={"detail": "not a PDF"})
    with pytest.raises(DeliveryError, match="HTTP 400"):
        apps.deliver("HIRO", [pdf("a.pdf")], {"mail_id": "x"})


@responses.activate
def test_deliver_unreachable(apps: AppInboxes) -> None:
    responses.post(HIRO, body=requests.ConnectionError("down"))
    with pytest.raises(DeliveryError, match="could not be reached"):
        apps.deliver("HIRO", [pdf("a.pdf")], {"mail_id": "x"})


@responses.activate
def test_check_reachable(apps: AppInboxes) -> None:
    responses.get("http://hiro.test/health", json={"ok": True})
    apps.check_reachable(["HIRO"])
    responses.replace(responses.GET, "http://hiro.test/health", status=500)
    with pytest.raises(DeliveryError, match="HIRO"):
        apps.check_reachable(["HIRO"])


def test_configured(apps: AppInboxes) -> None:
    assert apps.configured("HIRO")
    assert not apps.configured("HORSE")


def test_pdf_filter() -> None:
    assert is_pdf(pdf("a.pdf"))
    assert is_pdf(Attachment("scan", "application/pdf", PDF))
    assert not is_pdf(Attachment("a.pdf", "application/pdf", b"MZ fake"))
    assert not is_pdf(Attachment("logo.png", "image/png", b"\x89PNG"))
    assert not is_pdf(Attachment("huge.pdf", "application/pdf", b"%PDF" + b"0" * (30 * 1024 * 1024)))


def test_single_pdfs_adds_extension() -> None:
    deliveries = single_pdfs([Attachment("scan", "application/pdf", PDF), Attachment("x.png", "image/png", b"")])
    assert [[a.name for a in d] for d in deliveries] == [["scan.pdf"]]


def names(pair: list[Attachment]) -> list[str]:
    return [a.name for a in old_first(pair)]


def test_old_first() -> None:
    assert names([pdf("new_terms.pdf"), pdf("old_terms.pdf")]) == ["old_terms.pdf", "new_terms.pdf"]
    assert names([pdf("p_2026.pdf"), pdf("p_2025.pdf")]) == ["p_2025.pdf", "p_2026.pdf"]
    assert names([pdf("gammel police.pdf"), pdf("a ny.pdf")]) == ["gammel police.pdf", "a ny.pdf"]


def test_policy_pair_needs_two() -> None:
    with pytest.raises(ValueError, match="exactly two"):
        policy_pair([pdf("a.pdf")])


def test_question_text() -> None:
    message = make_message("m1", "Am I covered?", "My roof leaks.", sender="ann.b@kunde.test")
    question = question_text(message)
    text = question.data.decode("utf8")
    assert question.name.startswith("question_ann_b_")
    assert question.content_type == "text/plain"
    assert "From: ann.b@kunde.test" in text and "Subject: Am I covered?" in text and "My roof leaks." in text


def test_mail_note() -> None:
    message = make_message("m1", "Invoice", sender="a@b.c")
    note = mail_note(message)
    assert note["mail_id"] == message.mail_id
    assert note["from"] == "a@b.c"
    assert "url" not in note
