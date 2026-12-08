"""Helpers for writing attachments to disk safely on every OS."""

import re
from datetime import datetime
from pathlib import Path

from mail_router.mailbox import Attachment

_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {
    f"LPT{i}" for i in range(1, 10)
}
MAX_FOLDER_SUBJECT = 120


def sanitize_name(name: str, fallback: str = "attachment") -> str:
    """Return a file name that is valid on Windows, macOS and Linux."""
    cleaned = _UNSAFE.sub("_", name).strip().strip(".")
    if not cleaned:
        cleaned = fallback
    if cleaned.split(".")[0].upper() in _RESERVED:
        cleaned = "_" + cleaned
    return cleaned[:200]


def unique_path(path: Path) -> Path:
    """Return path, or path with _1, _2 and so on appended to the stem if it exists."""
    candidate = path
    counter = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}_{counter}{path.suffix}")
        counter += 1
    return candidate


def message_folder(target_dir: Path, received: datetime, subject: str) -> Path:
    """Folder for one message: yyyymmdd_HHMMSS_safe subject, truncated."""
    stamp = received.strftime("%Y%m%d_%H%M%S")
    safe_subject = sanitize_name(subject, "no subject").replace(" ", "_")
    name = f"{stamp}_{safe_subject}"[:MAX_FOLDER_SUBJECT].rstrip("._ ")
    return target_dir / name


def write_attachments(folder: Path, attachments: list[Attachment]) -> list[Path]:
    """Write attachments into folder without overwriting existing files."""
    written: list[Path] = []
    if attachments:
        folder.mkdir(parents=True, exist_ok=True)
    for attachment in attachments:
        path = unique_path(folder / sanitize_name(attachment.name))
        path.write_bytes(attachment.data)
        written.append(path)
    return written
