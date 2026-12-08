"""Health check and Horizon's demo controls, over HTTP.

GET /health answers 200 while the router runs. In demo mode Horizon's demo bar
calls GET /demo/status and POST /demo/pause, /demo/resume, /demo/reset and the
new task path, with its DEMO_CONTROL_TOKEN in a header. The demo mails are the
.eml files in DEMO_MAILS_DIR:

1. Reset empties the mailbox and the Horizon outbox. Then the demo mails arrive
   in the Inbox one at a time, one every DEMO_ARRIVAL_SECONDS, so each card
   starts in Mailbox and the board shows them going through one by one.
2. New task puts one random demo mail in the Inbox at once.
3. Pause stops both the arrivals and the routing.

Each delivered copy gets a new Message ID and date, so it is a new mail with a
new card in Horizon.
"""

import hmac
import json
import logging
import random
import threading
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formatdate, make_msgid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from mail_router.horizon import HorizonReporter
from mail_router.local_mailbox import LocalMailbox
from mail_router.processor import Processor

log = logging.getLogger(__name__)

TOKEN_HEADER = "x-demo-token"


def fresh_copy(data: bytes) -> tuple[bytes, str]:
    """The mail with a new Message ID and date. Return the bytes and the subject."""
    mail = BytesParser(policy=policy.default).parsebytes(data)
    subject = str(mail.get("Subject", ""))
    if isinstance(mail, EmailMessage):
        sender = str(mail.get("From", "demo@demo.test"))
        domain = sender.rsplit("@", 1)[-1].strip("> ") or "demo.test"
        del mail["Message-ID"]
        del mail["Date"]
        mail["Message-ID"] = make_msgid(domain=domain)
        mail["Date"] = formatdate(localtime=True)
        data = mail.as_bytes()
    return data, subject


class DemoControls:
    """What the demo bar can do with the router."""

    def __init__(
        self,
        processor: Processor,
        mailbox: LocalMailbox,
        demo_mails_dir: Path,
        rand: random.Random | None = None,
        arrival_seconds: float = 0.0,
    ) -> None:
        self.processor = processor
        self.mailbox = mailbox
        self.demo_mails_dir = demo_mails_dir
        self.arrival_seconds = arrival_seconds
        self._rand = rand or random.Random()
        self._counter = 0
        self.queue: list[Path] = []  # demo mails still to arrive
        self._feed_lock = threading.Lock()  # held while a mail is delivered or the queue changes
        self._feed_wake = threading.Event()

    def demo_mails(self) -> list[Path]:
        """The demo mails, mixed in the same order every time, so the apps take turns."""
        found: list[Path] = []
        if self.demo_mails_dir.is_dir():
            found = sorted(self.demo_mails_dir.glob("*.eml"))
            random.Random(7).shuffle(found)
        return found

    def status(self) -> dict[str, Any]:
        """Paused or not, as Horizon's demo bar expects."""
        return {"app": "MAIL", "paused": self.processor.paused.is_set()}

    def pause(self) -> dict[str, Any]:
        """Stop picking up mail after the current one."""
        self.processor.paused.set()
        return self.status()

    def resume(self) -> dict[str, Any]:
        """Pick up mail again, now."""
        self.processor.paused.clear()
        self.processor.wake()
        return self.status()

    def _deliver(self, path: Path) -> str:
        """Put a fresh copy in the Inbox; the caller holds the feed lock."""
        data, subject = fresh_copy(path.read_bytes())
        self._counter += 1
        self.mailbox.deliver(data, f"demo_{self._counter:04d}_{path.name}")
        log.info("Demo: mail %r arrived", subject)
        return subject

    def deliver_next(self) -> str | None:
        """Let the next queued demo mail arrive, unless paused. Return its subject."""
        subject: str | None = None
        with self._feed_lock:
            if self.queue and not self.processor.paused.is_set():
                subject = self._deliver(self.queue.pop(0))
        if subject is not None:
            self.processor.wake()
        return subject

    def _feed_loop(self) -> None:
        while not self.processor.stop_event.is_set():
            arrived = self.deliver_next()
            self._feed_wake.wait(self.arrival_seconds if arrived else 0.5)
            self._feed_wake.clear()

    def start(self) -> None:
        """Start letting queued demo mails arrive, in a background thread."""
        threading.Thread(target=self._feed_loop, name="demo mail", daemon=True).start()

    def reset(self) -> dict[str, Any]:
        """Empty the mailbox; then the demo mails arrive again, one at a time."""
        self.processor.interrupt.set()
        with self._feed_lock, self.processor.lock:
            deleted = self.mailbox.clear()
            reporter = self.processor.reporter
            if isinstance(reporter, HorizonReporter):
                reporter.reset()
            self.processor.arrived.clear()
            self.processor.setup()
            self.queue = self.demo_mails()
            started = [str(path.name) for path in self.queue]
        log.info("Demo reset: deleted %d mails, %d demo mails will arrive", deleted, len(started))
        self.processor.wake()
        self._feed_wake.set()
        return {**self.status(), "started": started}

    def new_task(self) -> dict[str, Any]:
        """Put one random demo mail in the Inbox now."""
        mails = self.demo_mails()
        started: str | None = None
        if mails:
            with self._feed_lock:
                started = self._deliver(self._rand.choice(mails))
            self.processor.wake()
        return {**self.status(), "started": started}


def _handler(controls: DemoControls | None, token: str | None) -> type[BaseHTTPRequestHandler]:
    """The request handler class; controls is None when demo mode is off."""

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: dict[str, Any]) -> None:
            payload = json.dumps(body).encode("utf8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _demo(self, method: str) -> None:
            actions = {
                ("GET", "/demo/status"): "status",
                ("POST", "/demo/pause"): "pause",
                ("POST", "/demo/resume"): "resume",
                ("POST", "/demo/reset"): "reset",
                ("POST", "/demo/new-task"): "new_task",
            }
            action = actions.get((method, self.path.split("?")[0]))
            given = self.headers.get(TOKEN_HEADER, "")
            if self.path.split("?")[0] == "/health" and method == "GET":
                self._send(200, {"status": "ok"})
            elif controls is None or action is None:
                self._send(404, {"error": "Not found, or demo mode is off"})
            elif not token or not hmac.compare_digest(given, token):
                self._send(403, {"error": "Wrong demo control token"})
            else:
                try:
                    self._send(200, getattr(controls, action)())
                except Exception:
                    log.exception("Demo action %s failed", action)
                    self._send(500, {"error": "Demo action failed"})

        def do_GET(self) -> None:
            self._demo("GET")

        def do_POST(self) -> None:
            self._demo("POST")

        def log_message(self, format: str, *args: Any) -> None:
            log.debug("HTTP %s", format % args)

    return Handler


def start_http(port: int, controls: DemoControls | None, token: str | None) -> ThreadingHTTPServer:
    """Serve /health, and the demo controls when given, in a background thread."""
    server = ThreadingHTTPServer(("0.0.0.0", port), _handler(controls, token))
    threading.Thread(target=server.serve_forever, name="http", daemon=True).start()
    log.info("HTTP on port %d%s", port, " with demo controls" if controls else "")
    return server
