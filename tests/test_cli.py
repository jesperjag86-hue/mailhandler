from datetime import UTC, datetime
from pathlib import Path

import pytest

from mail_router.__main__ import main, message_from_file

EML = """From: Billing <billing@nordlys.test>
To: ai@company.test
Subject: Faktura 4471
Content-Type: text/plain; charset=utf-8

Hej, vedhæftet er fakturaen.
"""


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CLASSIFIER", "keywords")
    monkeypatch.setenv("LOCAL_MAILBOX_DIR", str(tmp_path / "mailbox"))
    monkeypatch.setenv("ATTACHMENT_DIR", str(tmp_path / "att"))
    for key in ("HORIZON_URL", "HIRO_INBOX", "HIPPO_INBOX", "HORSE_INBOX", "HARE_INBOX"):
        monkeypatch.delenv(key, raising=False)


def test_classify_eml(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "sample.eml"
    path.write_text(EML, encoding="utf8")
    assert main(["classify", str(path)]) == 0
    assert capsys.readouterr().out.strip() == "Invoice"


def test_classify_txt(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "q.txt"
    path.write_text("Subject: Spørgsmål\nEr jeg dækket?", encoding="utf8")
    assert main(["classify", str(path)]) == 0
    assert capsys.readouterr().out.strip() == "Q&A"


def test_message_from_eml(tmp_path: Path) -> None:
    path = tmp_path / "a.eml"
    path.write_text(EML, encoding="utf8")
    message = message_from_file(path)
    assert message.subject == "Faktura 4471"
    assert "fakturaen" in message.body_text


def test_missing_config_exit_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("POLL_SECONDS", "soon")
    assert main(["once"]) == 2
    assert "POLL_SECONDS" in capsys.readouterr().err


def test_samples_once_and_evaluate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["samples"]) == 0
    assert len(list((tmp_path / "mailbox" / "Inbox").glob("*.eml"))) == 12
    assert main(["evaluate"]) == 1  # keywords miss the vague samples
    out = capsys.readouterr().out
    assert "Accuracy: " in out and "MISS" in out
    assert main(["once"]) == 0
    filed = list((tmp_path / "mailbox" / "Inbox" / "Processed").rglob("*.eml"))
    assert len(filed) == 12
    assert list((tmp_path / "mailbox" / "Inbox").glob("*.eml")) == []


def test_evaluate_empty_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["evaluate", str(tmp_path)]) == 0
    assert "no samples found" in capsys.readouterr().out


def test_attachments_from_file(tmp_path: Path) -> None:
    from mail_router.__main__ import attachments_from_file
    from mail_router.samples import SAMPLES, build_eml

    path = tmp_path / "a.eml"
    path.write_bytes(build_eml(SAMPLES[5], datetime(2026, 1, 1, tzinfo=UTC)))
    assert [a.name for a in attachments_from_file(path)] == ["Police_778120_2026.pdf", "Police_778120_2027.pdf"]
    assert attachments_from_file(tmp_path / "x.txt") == []
