"""The demo controls: reset and new task deliver the demo mails again."""

import json
import random
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from mail_router.classifiers.keywords import KeywordClassifier
from mail_router.config import Settings
from mail_router.demo import DemoControls, fresh_copy, start_http
from mail_router.handlers import HANDLERS
from mail_router.local_mailbox import INBOX, LocalMailbox
from mail_router.processor import Processor
from mail_router.samples import SAMPLES, write_samples

TOKEN = "secret"


@pytest.fixture
def setup(tmp_path: Path) -> tuple[DemoControls, LocalMailbox, Processor]:
    demo_dir = tmp_path / "demo_mails"
    write_samples(demo_dir, SAMPLES[:3])
    mailbox = LocalMailbox(tmp_path / "mailbox")
    settings = Settings(local_mailbox_dir=tmp_path / "mailbox", attachment_dir=tmp_path / "att")
    processor = Processor(mailbox, KeywordClassifier(), HANDLERS, settings)
    processor.setup()
    return DemoControls(processor, mailbox, demo_dir, random.Random(1)), mailbox, processor


def test_fresh_copy_is_a_new_mail(tmp_path: Path) -> None:
    path = write_samples(tmp_path, SAMPLES[:1])[0]
    original = path.read_bytes()
    first, subject = fresh_copy(original)
    second, _ = fresh_copy(original)
    assert subject == SAMPLES[0].subject
    assert first != second
    assert b"Message-ID" in first


def test_reset_empties_the_mailbox_and_delivers_the_demo_mails(
    setup: tuple[DemoControls, LocalMailbox, Processor],
) -> None:
    controls, mailbox, processor = setup
    controls.reset()
    _arrive_all(controls)
    processor.run_once()
    assert mailbox.fetch_unflagged(10) == []
    reply = controls.reset()
    assert len(reply["started"]) == 3
    assert list((mailbox.root / INBOX).rglob("*.eml")) == []  # they arrive one at a time
    subjects = _arrive_all(controls)
    inbox = mailbox.fetch_unflagged(10)
    assert [m.subject for m in inbox] == subjects
    assert len(subjects) == 3
    ids_before = {m.mail_id for m in inbox}
    controls.reset()
    _arrive_all(controls)
    assert ids_before.isdisjoint({m.mail_id for m in mailbox.fetch_unflagged(10)})


def _arrive_all(controls: DemoControls) -> list[str]:
    subjects: list[str] = []
    subject = controls.deliver_next()
    while subject is not None:
        subjects.append(subject)
        subject = controls.deliver_next()
    return subjects


def test_paused_mail_does_not_arrive(setup: tuple[DemoControls, LocalMailbox, Processor]) -> None:
    controls, _, _ = setup
    controls.reset()
    controls.pause()
    assert controls.deliver_next() is None
    controls.resume()
    assert controls.deliver_next() is not None


def test_new_task_and_pause(setup: tuple[DemoControls, LocalMailbox, Processor]) -> None:
    controls, mailbox, processor = setup
    reply = controls.new_task()
    assert reply["started"] in [s.subject for s in SAMPLES[:3]]
    assert len(mailbox.fetch_unflagged(10)) == 1
    assert controls.pause()["paused"] is True
    assert processor.run_once().handled == 0
    assert controls.resume()["paused"] is False
    assert processor.run_once().handled == 1


def _call(port: int, method: str, path: str, token: str | None = TOKEN) -> tuple[int, dict[str, Any]]:
    headers = {"x-demo-token": token} if token else {}
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method, headers=headers)
    status = 0
    body: dict[str, Any] = {}
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            status = response.status
            body = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        status = exc.code
    return status, body


def test_http(setup: tuple[DemoControls, LocalMailbox, Processor]) -> None:
    controls, _, _ = setup
    server = start_http(0, controls, TOKEN)
    port = server.server_address[1]
    try:
        assert _call(port, "GET", "/health", None)[0] == 200
        assert _call(port, "GET", "/demo/status", "wrong")[0] == 403
        assert _call(port, "GET", "/demo/status") == (200, {"app": "MAIL", "paused": False})
        status, body = _call(port, "POST", "/demo/reset")
        assert status == 200
        assert len(body["started"]) == 3
        assert _call(port, "POST", "/demo/new-task")[1]["started"]
        assert _call(port, "GET", "/nothing")[0] == 404
    finally:
        server.shutdown()


def test_without_demo_mode_only_health() -> None:
    server = start_http(0, None, None)
    port = server.server_address[1]
    try:
        assert _call(port, "GET", "/health", None)[0] == 200
        assert _call(port, "POST", "/demo/reset")[0] == 404
    finally:
        server.shutdown()
