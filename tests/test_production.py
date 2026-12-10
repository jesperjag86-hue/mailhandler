"""HORIZON_ENV=prod: the mail handler refuses to start on test-only settings (production.py)."""

import pytest

from mail_router.__main__ import main
from mail_router.production import UnsafeForProduction, refuse_unsafe


def test_prod_refuses_the_local_mailbox_demo_mode_and_unapproved_classifiers():
    with pytest.raises(UnsafeForProduction) as refused:
        refuse_unsafe({"HORIZON_ENV": "prod"}, demo_mode=True, services={"mistral"}, local_mailbox=True)
    reason = str(refused.value)
    assert "DEMO_MODE" in reason and "local folder" in reason and "'mistral'" in reason


def test_keywords_and_ollama_never_send_mail_out():
    env = {"HORIZON_ENV": "prod"}
    from mail_router.production import problems

    assert problems(env, services={"keywords", "ollama"}) == []


def test_once_does_not_start_in_prod(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("HORIZON_ENV", "prod")
    monkeypatch.setenv("LOCAL_MAILBOX_DIR", str(tmp_path / "mailbox"))
    with pytest.raises(UnsafeForProduction, match="local folder"):
        main(["once"])


def test_once_runs_outside_prod(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HORIZON_ENV", "test")
    monkeypatch.setenv("CLASSIFIER", "keywords")
    monkeypatch.setenv("LOCAL_MAILBOX_DIR", str(tmp_path / "mailbox"))
    monkeypatch.setenv("ATTACHMENT_DIR", str(tmp_path / "att"))
    monkeypatch.setenv("HORIZON_OUTBOX", str(tmp_path / "outbox.json"))
    assert main(["once"]) == 0
