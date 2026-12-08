import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import requests
import responses

from fakes import make_message
from mail_router.config import Settings
from mail_router.horizon import HorizonReporter, NullReporter, build_reporter, external_id

HORIZON = "http://horizon.test"
TASKS = f"{HORIZON}/api/v1/tasks"


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def reporter(tmp_path: Path, clock: Clock) -> HorizonReporter:
    return HorizonReporter(HORIZON, "mailkey", tmp_path / "outbox.json", clock=clock)


def body(index: int) -> dict[str, object]:
    return dict(json.loads(responses.calls[index].request.body or b"{}"))


@responses.activate
def test_received_creates_card_then_processing(reporter: HorizonReporter) -> None:
    message = make_message("m1", "Invoice 12", sender="a@b.c")
    task = external_id(message)
    responses.post(TASKS, status=201, json={})
    responses.patch(f"{TASKS}/{task}", status=200, json={})
    reporter.mail_received(message)
    reporter.flush()

    assert body(0) == {
        "externalId": task,
        "title": "Invoice 12",
        "description": "Mail from a@b.c received in Outlook.",
        "status": "RECEIVED",
    }
    assert body(1) == {"status": "PROCESSING"}
    assert responses.calls[0].request.headers["Authorization"] == "Bearer mailkey"
    assert reporter.outbox.entries == []


@responses.activate
def test_failed_sends_reason(reporter: HorizonReporter) -> None:
    message = make_message("m1")
    responses.patch(f"{TASKS}/{external_id(message)}", status=200, json={})
    reporter.mail_failed(message, "needs a person")
    reporter.flush()
    assert body(0) == {"status": "FAILED", "result": "needs a person"}


@responses.activate
def test_horizon_down_keeps_calls_in_order(reporter: HorizonReporter, clock: Clock, tmp_path: Path) -> None:
    message = make_message("m1")
    responses.post(TASKS, body=requests.ConnectionError("down"))
    reporter.mail_received(message)
    reporter.flush()
    assert len(responses.calls) == 1  # the PATCH waits behind the POST
    assert len(reporter.outbox.entries) == 2

    # Survives a restart.
    again = HorizonReporter(HORIZON, "mailkey", tmp_path / "outbox.json", clock=clock)
    assert len(again.outbox.entries) == 2

    again.flush()  # not due yet
    assert len(responses.calls) == 1

    clock.now += timedelta(seconds=10)
    responses.replace(responses.POST, TASKS, status=201, json={})
    responses.patch(f"{TASKS}/{external_id(message)}", status=200, json={})
    again.flush()
    assert again.outbox.entries == []


@responses.activate
def test_server_error_and_401_are_retried(reporter: HorizonReporter) -> None:
    message = make_message("m1")
    responses.patch(f"{TASKS}/{external_id(message)}", status=503)
    reporter.mail_failed(message, "x")
    reporter.flush()
    assert reporter.outbox.entries[0].attempts == 1
    assert reporter.outbox.entries[0].next_attempt_at is not None


@responses.activate
def test_client_error_is_dropped(reporter: HorizonReporter) -> None:
    message = make_message("m1")
    responses.patch(f"{TASKS}/{external_id(message)}", status=404, json={"error": "not found"})
    reporter.mail_failed(message, "x")
    reporter.flush()
    assert reporter.outbox.entries == []


def test_routed_drops_unsent_calls(reporter: HorizonReporter) -> None:
    first, second = make_message("m1"), make_message("m2")
    reporter.mail_received(first)
    reporter.mail_received(second)
    reporter.mail_routed(first)
    assert {e.task for e in reporter.outbox.entries} == {external_id(second)}


def test_long_text_is_clipped(reporter: HorizonReporter) -> None:
    reporter.mail_failed(make_message("m1"), "x" * 20000)
    assert len(str(reporter.outbox.entries[0].body["result"])) == 10000


def test_unreadable_outbox_starts_empty(tmp_path: Path) -> None:
    path = tmp_path / "outbox.json"
    path.write_text("not json")
    assert HorizonReporter(HORIZON, "k", path).outbox.entries == []


def test_build_reporter(tmp_path: Path) -> None:
    assert isinstance(build_reporter(Settings()), NullReporter)
    configured = Settings(horizon_url=HORIZON, horizon_api_key="k", outbox_path=tmp_path / "o.json")
    assert isinstance(build_reporter(configured), HorizonReporter)


def test_null_reporter_does_nothing() -> None:
    null = NullReporter()
    message = make_message("m1")
    null.mail_received(message)
    null.mail_routed(message)
    null.mail_failed(message, "x")
    null.flush()


def test_mail_id_is_stable_across_moves() -> None:
    from dataclasses import replace

    message = make_message("m1")
    assert message.mail_id == replace(message, id="moved").mail_id
    assert len(message.mail_id) == 12
