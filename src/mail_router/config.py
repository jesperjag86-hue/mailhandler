"""Settings loaded from the environment, with .env support."""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

APPS = ("HIRO", "HIPPO", "HORSE", "HARE")


class ConfigError(Exception):
    """Raised when the configuration is incomplete or invalid."""


@dataclass(frozen=True)
class Settings:
    """Runtime settings for the mail router."""

    local_mailbox_dir: Path = Path("data/mailbox")
    target_folder: str = "Processed"
    poll_seconds: int = 60
    batch_size: int = 25
    classifier: str | None = None  # None: ClassifyParams.provider in hyperparams.py decides
    ollama_url: str = "http://localhost:11434"
    attachment_dir: Path = Path("data/attachments")
    stale_minutes: int = 30
    log_level: str = "INFO"
    horizon_url: str | None = None
    horizon_api_key: str | None = None
    outbox_path: Path = Path("data/horizon_outbox.json")
    inbox_token: str | None = None
    app_inboxes: dict[str, str] = field(default_factory=dict)
    # HTTP for /health and Horizon's demo controls; None: no HTTP server.
    http_port: int | None = None
    demo_mode: bool = False
    demo_control_token: str | None = None
    demo_mails_dir: Path = Path("data/demo_mails")
    # Pace, so each mail can be followed on Horizon's board (0: as fast as possible).
    pickup_seconds: float = 0.0  # a new mail waits at least this long in the Inbox (Mailbox)
    processing_seconds: float = 0.0  # and at least this long in Processing before the hand over
    demo_arrival_seconds: float = 0.0  # after a demo reset, one demo mail arrives every this many seconds

    @property
    def horizon_enabled(self) -> bool:
        """True when Horizon reporting is configured."""
        return bool(self.horizon_url and self.horizon_api_key)


def _optional(env: Mapping[str, str], key: str) -> str | None:
    value = env.get(key, "").strip()
    result: str | None = value if value else None
    return result


def _text(env: Mapping[str, str], key: str, default: str) -> str:
    value = _optional(env, key)
    return value if value is not None else default


def _seconds(env: Mapping[str, str], key: str, problems: list[str]) -> float:
    raw = _optional(env, key)
    result = 0.0
    if raw is not None:
        try:
            result = float(raw)
        except ValueError:
            problems.append(f"{key} must be a number of seconds, got {raw!r}")
        if result < 0:
            problems.append(f"{key} must not be negative, got {raw}")
            result = 0.0
    return result


def _positive_int(env: Mapping[str, str], key: str, default: int, problems: list[str]) -> int:
    raw = _optional(env, key)
    result = default
    if raw is not None:
        try:
            result = int(raw)
        except ValueError:
            problems.append(f"{key} must be an integer, got {raw!r}")
        else:
            if result <= 0:
                problems.append(f"{key} must be positive, got {result}")
                result = default
    return result


def load_settings(env: Mapping[str, str] | None = None, *, use_dotenv: bool = True) -> Settings:
    """Build Settings from the environment and validate them.

    Raises ConfigError listing every problem found.
    """
    if env is None:
        if use_dotenv:
            load_dotenv()
        env = os.environ

    problems: list[str] = []
    classifier = (_optional(env, "CLASSIFIER") or "").lower() or None
    if classifier not in (None, "keywords", "ollama", "gemini", "mistral"):
        problems.append(f"CLASSIFIER must be 'mistral', 'gemini', 'ollama' or 'keywords', got {classifier!r}")

    poll_seconds = _positive_int(env, "POLL_SECONDS", 60, problems)
    batch_size = _positive_int(env, "BATCH_SIZE", 25, problems)
    stale_minutes = _positive_int(env, "STALE_MINUTES", 30, problems)

    horizon_url = _optional(env, "HORIZON_URL")
    horizon_api_key = _optional(env, "HORIZON_API_KEY")
    if horizon_url is not None and horizon_api_key is None:
        problems.append("HORIZON_API_KEY is required when HORIZON_URL is set")
    app_inboxes = {app: url for app in APPS if (url := _optional(env, f"{app}_INBOX"))}
    inbox_token = _optional(env, "INBOX_TOKEN")
    if app_inboxes and inbox_token is None:
        problems.append("INBOX_TOKEN is required when an app inbox URL is set")

    http_port = _positive_int(env, "HTTP_PORT", 0, problems) if _optional(env, "HTTP_PORT") else None
    demo_mode = _text(env, "DEMO_MODE", "false").lower() == "true"
    demo_control_token = _optional(env, "DEMO_CONTROL_TOKEN")
    if demo_mode and http_port is not None and demo_control_token is None:
        problems.append("DEMO_CONTROL_TOKEN is required when DEMO_MODE is true and HTTP_PORT is set")

    pickup_seconds = _seconds(env, "PICKUP_SECONDS", problems)
    processing_seconds = _seconds(env, "PROCESSING_SECONDS", problems)
    demo_arrival_seconds = _seconds(env, "DEMO_ARRIVAL_SECONDS", problems)

    if problems:
        raise ConfigError("Invalid configuration:\n  " + "\n  ".join(problems))

    return Settings(
        local_mailbox_dir=Path(_text(env, "LOCAL_MAILBOX_DIR", "data/mailbox")),
        target_folder=_text(env, "TARGET_FOLDER", "Processed"),
        poll_seconds=poll_seconds,
        batch_size=batch_size,
        classifier=classifier,
        ollama_url=_text(env, "OLLAMA_URL", "http://localhost:11434").rstrip("/"),
        attachment_dir=Path(_text(env, "ATTACHMENT_DIR", "data/attachments")),
        stale_minutes=stale_minutes,
        log_level=_text(env, "LOG_LEVEL", "INFO").upper(),
        horizon_url=horizon_url.rstrip("/") if horizon_url else None,
        horizon_api_key=horizon_api_key,
        outbox_path=Path(_text(env, "HORIZON_OUTBOX", "data/horizon_outbox.json")),
        inbox_token=inbox_token,
        app_inboxes=app_inboxes,
        http_port=http_port,
        demo_mode=demo_mode,
        demo_control_token=demo_control_token,
        demo_mails_dir=Path(_text(env, "DEMO_MAILS_DIR", "data/demo_mails")),
        pickup_seconds=pickup_seconds,
        processing_seconds=processing_seconds,
        demo_arrival_seconds=demo_arrival_seconds,
    )
