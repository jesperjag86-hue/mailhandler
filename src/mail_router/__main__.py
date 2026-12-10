"""Command line entry point: python -m mail_router <command>."""

import argparse
import os
import logging
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path

from hyperparams import RouterConfig
from mail_router.apps import AppInboxes
from mail_router.classifiers import Classifier, build_classifier, provider_name
from mail_router.config import ConfigError, Settings, load_settings
from mail_router.production import refuse_unsafe
from mail_router.demo import DemoControls, start_http
from mail_router.handlers import HANDLERS
from mail_router.horizon import build_reporter
from mail_router.local_mailbox import INBOX, LocalMailbox
from mail_router.logging_setup import configure_logging
from mail_router.mailbox import Attachment, Message
from mail_router.processor import Processor
from mail_router.samples import EXPECTED_HEADER, write_samples

log = logging.getLogger("mail_router")

CONFIG = RouterConfig()  # hyperparams.py: edit the defaults there


def message_from_file(path: Path) -> Message:
    """Read a .eml or .txt file into a Message for offline classification."""
    subject = ""
    sender = ""
    body = ""
    if path.suffix.lower() == ".eml":
        with path.open("rb") as handle:
            parsed = BytesParser(policy=policy.default).parse(handle)
        subject = str(parsed.get("Subject", ""))
        sender = str(parsed.get("From", ""))
        part = parsed.get_body(preferencelist=("plain", "html")) if isinstance(parsed, EmailMessage) else None
        body = part.get_content() if part is not None else ""
    else:
        text = path.read_text(encoding="utf8", errors="replace")
        first, _, rest = text.partition("\n")
        subject = first.removeprefix("Subject:").strip()
        body = rest
    return Message(
        id=path.name,
        subject=subject,
        sender=sender,
        received=datetime.now(UTC),
        body_text=body,
        categories=(),
        has_attachments=False,
    )


def attachments_from_file(path: Path) -> list[Attachment]:
    """File attachments of a .eml file; none for other files."""
    found: list[Attachment] = []
    if path.suffix.lower() == ".eml":
        with path.open("rb") as handle:
            parsed = BytesParser(policy=policy.default).parse(handle)
        if isinstance(parsed, EmailMessage):
            for part in parsed.iter_attachments():
                data = part.get_payload(decode=True)
                if isinstance(data, bytes):
                    found.append(Attachment(part.get_filename() or "attachment", part.get_content_type(), data))
    return found


def _file_classifier(settings: Settings, files: dict[str, Path]) -> Classifier:
    """A classifier that reads attachments from the files it is given, by message id."""
    return build_classifier(settings, CONFIG, lambda message: attachments_from_file(files[message.id]))


def _cmd_classify(settings: Settings, file: Path) -> int:
    message = message_from_file(file)
    classifier = _file_classifier(settings, {message.id: file})
    print(classifier.classify(replace(message, has_attachments=bool(attachments_from_file(file)))).value)
    return 0


def _cmd_samples(settings: Settings) -> int:
    written = write_samples(settings.local_mailbox_dir / INBOX)
    print(f"Wrote {len(written)} sample mails to {settings.local_mailbox_dir / INBOX}")
    return 0


def _cmd_evaluate(settings: Settings, folder: Path | None) -> int:
    """Classify every mail with an expected topic and report the accuracy."""
    root = folder or settings.local_mailbox_dir
    files: dict[str, Path] = {}
    expected: dict[str, str] = {}
    for path in sorted(root.rglob("*.eml")):
        with path.open("rb") as handle:
            topic = BytesParser(policy=policy.default).parse(handle, headersonly=True).get(EXPECTED_HEADER)
        if topic:
            files[path.name] = path
            expected[path.name] = str(topic)
    classifier = _file_classifier(settings, files)
    right = 0
    provider = provider_name(settings, CONFIG)
    print(f"Classifier: {provider} ({CONFIG.classify.model_for(provider) or 'rules'})")
    for name, path in files.items():
        message = replace(message_from_file(path), has_attachments=True)
        got = classifier.classify(message).value
        right += int(got == expected[name])
        mark = "ok  " if got == expected[name] else "MISS"
        print(f"{mark} {expected[name]:<15} {got:<15} {message.subject[:50]}")
    total = len(files)
    print(f"Accuracy: {right}/{total}" + (f" ({100 * right / total:.0f}%)" if total else " (no samples found)"))
    return 0 if right == total else 1


def _build_processor(settings: Settings, mailbox: LocalMailbox | None = None) -> Processor:
    box = mailbox or LocalMailbox(settings.local_mailbox_dir)
    apps = AppInboxes(settings.app_inboxes, settings.inbox_token) if settings.app_inboxes else None
    return Processor(
        box,
        build_classifier(settings, CONFIG, box.fetch_attachments),
        HANDLERS,
        settings,
        reporter=build_reporter(settings),
        apps=apps,
    )


def _cmd_once(settings: Settings) -> int:
    processor = _build_processor(settings)
    processor.setup()
    processor.recover_stale()
    stats = processor.run_once()
    print(stats.summary())
    return 1 if stats.failed else 0


def _cmd_run(settings: Settings) -> int:
    mailbox = LocalMailbox(settings.local_mailbox_dir)
    processor = _build_processor(settings, mailbox)
    server = None
    if settings.http_port is not None:
        controls = None
        if settings.demo_mode:
            controls = DemoControls(
                processor, mailbox, settings.demo_mails_dir, arrival_seconds=settings.demo_arrival_seconds
            )
            controls.start()
        server = start_http(settings.http_port, controls, settings.demo_control_token)
    processor.run_forever(settings.poll_seconds)
    if server is not None:
        server.shutdown()
    return 0


def build_parser() -> argparse.ArgumentParser:
    """The argument parser with one subcommand per action."""
    parser = argparse.ArgumentParser(prog="mail_router", description="Route Outlook mail by topic.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("samples", help="write sample Outlook mails into the local Inbox")
    evaluate = sub.add_parser("evaluate", help="classify the sample mails and report the accuracy")
    evaluate.add_argument("folder", type=Path, nargs="?", default=None)
    sub.add_parser("once", help="process the Inbox once and exit")
    sub.add_parser("run", help="process the Inbox forever")
    classify = sub.add_parser("classify", help="print the topic of a .eml or .txt file")
    classify.add_argument("file", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return the exit code."""
    args = build_parser().parse_args(argv)
    code = 2
    try:
        settings = load_settings()
        quiet = args.command in ("classify", "evaluate")
        configure_logging("WARNING" if quiet else settings.log_level)
        if args.command == "classify":
            code = _cmd_classify(settings, args.file)
        elif args.command == "evaluate":
            code = _cmd_evaluate(settings, args.folder)
        else:
            if args.command in ("once", "run"):  # HORIZON_ENV=prod: refuse settings meant for tests
                refuse_unsafe(os.environ, demo_mode=settings.demo_mode,
                              services={provider_name(settings, CONFIG)}, local_mailbox=True)
            commands = {"once": _cmd_once, "run": _cmd_run, "samples": _cmd_samples}
            code = commands[args.command](settings)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
    except Exception as exc:
        log.exception("Command %s failed", args.command)
        print(f"Error: {exc}", file=sys.stderr)
        code = 1
    return code


if __name__ == "__main__":
    sys.exit(main())
