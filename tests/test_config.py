from pathlib import Path

import pytest

from mail_router.config import ConfigError, load_settings


def test_defaults() -> None:
    settings = load_settings({})
    assert settings.poll_seconds == 60
    assert settings.classifier is None
    assert not settings.horizon_enabled
    assert settings.app_inboxes == {}


def test_local_defaults() -> None:
    settings = load_settings({})
    assert settings.local_mailbox_dir == Path("data/mailbox")
    assert settings.classifier is None


def test_classifier_override() -> None:
    assert load_settings({"CLASSIFIER": "Gemini"}).classifier == "gemini"


def test_bad_values_are_listed_together() -> None:
    with pytest.raises(ConfigError) as info:
        load_settings({"POLL_SECONDS": "soon", "BATCH_SIZE": "0", "CLASSIFIER": "magic"})
    text = str(info.value)
    assert "POLL_SECONDS" in text
    assert "BATCH_SIZE" in text
    assert "CLASSIFIER" in text


def test_horizon_settings() -> None:
    settings = load_settings(
        {
            "HORIZON_URL": "http://localhost:3000/",
            "HORIZON_API_KEY": "key",
            "HIRO_INBOX": "http://localhost:8001/inbox",
            "INBOX_TOKEN": "tok",
        }
    )
    assert settings.horizon_enabled
    assert settings.horizon_url == "http://localhost:3000"
    assert settings.app_inboxes == {"HIRO": "http://localhost:8001/inbox"}


def test_horizon_needs_key_and_inbox_needs_token() -> None:
    with pytest.raises(ConfigError) as info:
        load_settings({"HORIZON_URL": "http://h", "HIPPO_INBOX": "http://x/inbox"})
    assert "HORIZON_API_KEY" in str(info.value)
    assert "INBOX_TOKEN" in str(info.value)
