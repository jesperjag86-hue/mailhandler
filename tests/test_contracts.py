"""The mail handler's side of the contracts in horizon/contracts: the note that goes with
every hand over (inbox.openapi.yaml) and its updates for Horizon's board (tasks.openapi.yaml).

The contracts are found next to this project (../horizon/contracts) or at HORIZON_CONTRACTS;
without them these tests are skipped."""

import json
import os
import re
from pathlib import Path

import pytest
import responses
import yaml
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from fakes import make_message
from mail_router.apps import mail_note
from mail_router.horizon import HorizonReporter

DIR = Path(os.environ.get("HORIZON_CONTRACTS") or Path(__file__).resolve().parents[2] / "horizon" / "contracts")
if not (DIR / "tasks.openapi.yaml").is_file():
    pytest.skip(f"no contracts at {DIR} (set HORIZON_CONTRACTS)", allow_module_level=True)

DOCS = {name: yaml.safe_load((DIR / f"{name}.openapi.yaml").read_text()) for name in ("tasks", "inbox", "app")}
REGISTRY = Registry().with_resources(
    (name, Resource.from_contents(doc, default_specification=DRAFT202012)) for name, doc in DOCS.items()
)


def check(value: object, file: str, schema: str) -> None:
    """Fail with every difference between value and the contract's schema."""
    validator = Draft202012Validator(
        {"$ref": f"{file}#/components/schemas/{schema}"},
        registry=REGISTRY,
        format_checker=Draft202012Validator.FORMAT_CHECKER,
    )
    errors = [f"{'/'.join(map(str, e.absolute_path)) or '(top)'}: {e.message}" for e in validator.iter_errors(value)]
    assert not errors, f"{schema} does not match contracts/{file}.openapi.yaml: {errors}"


def test_the_note_with_every_hand_over() -> None:
    check(mail_note(make_message("m1", "Three invoices", sender="a@b.c")), "inbox", "MailNote")


@responses.activate
def test_the_updates_for_horizons_board(tmp_path: Path) -> None:
    tasks = re.compile(r"http://horizon\.test/api/v1/tasks.*")
    responses.add(responses.POST, tasks, status=201, json={})
    responses.add(responses.PATCH, tasks, status=200, json={})
    reporter = HorizonReporter("http://horizon.test", "mailkey", tmp_path / "outbox.json")
    routed, failed = make_message("m1", "Invoice 12", sender="a@b.c"), make_message("m2", "", sender="x@y.z")
    reporter.mail_arrived(routed)
    reporter.mail_received(routed)
    reporter.mail_routed(routed)
    reporter.mail_received(failed)
    reporter.mail_failed(failed, "No app takes this topic")
    reporter.flush()
    sent = [(call.request.method, json.loads(call.request.body or b"{}")) for call in responses.calls]
    assert {method for method, _ in sent} == {"POST", "PATCH"}
    for method, body in sent:
        check(body, "tasks", "CreateTask" if method == "POST" else "UpdateTask")
    statuses = [body.get("status") for _, body in sent]
    assert "RECEIVED" in statuses and "PROCESSING" in statuses and "FAILED" in statuses
