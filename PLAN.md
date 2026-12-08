# Build plan: Outlook mail router (Python, Microsoft Graph)

You are building a Python service that watches an Outlook mailbox, classifies each incoming email into a topic, runs a handler for that topic, and files the email into a topic folder. Read this whole plan before writing code, then build it milestone by milestone. Run the tests after every milestone.

## 1. Goal

A small, robust, free to run service that:

1. Picks up every **unflagged** message in the Inbox (read or unread).
2. Flags it and adds the Outlook category `Processing`, so it is visibly in progress and never picked up twice.
3. Classifies it into one of five topics: `Invoice`, `New policy`, `Compare policy`, `Q&A`, `Other`.
4. Runs the handler for that topic.
5. On success: marks it read, sets the flag to complete, replaces `Processing` with the topic name as category, and moves it to `Inbox/Processed/<Topic>`.
6. On failure: leaves it in the Inbox, still flagged, with category `Failed`, and logs the exception. Because it stays flagged it is skipped until a person clears the flag, which acts as "retry".

## 2. Hard constraints

1. **Microsoft Graph API only.** Do not use COM, pywin32 or anything tied to the Outlook desktop app. It must work regardless of which Outlook client the user runs (new Outlook, classic, web).
2. **Free.** No paid services. The optional LLM classifier uses a local Ollama server.
3. **Python 3.11+**, runs on Windows, macOS and Linux.
4. **Minimal dependencies:** `msal`, `requests`, `python-dotenv`. Dev: `pytest`, `responses`, `ruff`, `mypy`.
5. **Single exit point per function.** Every function and method has at most one `return` statement, placed at the end. Use a result variable and flags instead of early returns. No `return` inside loops or `try` blocks. Generators are fine. Raising exceptions for errors is fine. This is a firm style rule of the owner; check every file for it before finishing.
6. **No dashes in prose.** Comments, docstrings, README and log messages must not use hyphens, en dashes or em dashes as punctuation or in compound words (write "well known", not "well-known"). Code syntax, CLI output from third party tools and identifiers are exempt.
7. Type hints everywhere; `mypy` in strict mode passes. `ruff check` passes.
8. Never log tokens, secrets or full email bodies. Subjects and sender addresses at INFO are fine.

## 3. Project layout

```
mailhandler/
    pyproject.toml
    README.md
    .env.example
    .gitignore                 (include .env, .token_cache.json, attachments/)
    src/mail_router/
        __init__.py
        __main__.py            CLI entry: python -m mail_router <command>
        config.py              Settings dataclass loaded from environment / .env
        auth.py                DelegatedAuth, AppAuth, TokenProvider protocol
        graph.py               GraphMailbox: HTTP client for Graph mail endpoints
        mailbox.py             Mailbox protocol + Message dataclass
        topics.py              Topic enum
        classifiers/
            __init__.py        Classifier protocol + factory by name
            keywords.py        KeywordClassifier
            ollama.py          OllamaClassifier with keyword fallback
        handlers/
            __init__.py        HANDLERS registry: Topic to handler
            invoice.py
            new_policy.py
            compare_policy.py
            qa.py
            other.py
        processor.py           Core loop: flag, classify, handle, file
        logging_setup.py
    tests/
        fakes.py               FakeMailbox implementing the Mailbox protocol
        test_keywords.py
        test_ollama.py
        test_processor.py
        test_graph.py          HTTP level tests with the responses library
        test_auth.py
        test_config.py
```

## 4. Configuration (`config.py`)

Load from environment variables, with `.env` support via python-dotenv. Validate on startup and fail with a clear message listing what is missing.

| Variable | Default | Purpose |
|---|---|---|
| `GRAPH_CLIENT_ID` | required | App registration id |
| `GRAPH_TENANT_ID` | `organizations` | Tenant id or domain; `consumers` for outlook.com accounts |
| `AUTH_MODE` | `delegated` | `delegated` or `app` |
| `GRAPH_CLIENT_SECRET` | none | Required only when `AUTH_MODE=app` |
| `MAILBOX` | none | Mailbox address. Optional in delegated mode (own mailbox). Required in app mode |
| `TOKEN_CACHE` | `.token_cache.json` | Token cache path for delegated mode |
| `TARGET_FOLDER` | `Processed` | Parent folder under Inbox for topic folders |
| `POLL_SECONDS` | `60` | Poll interval for the `run` command |
| `BATCH_SIZE` | `25` | Messages per Graph page |
| `CLASSIFIER` | `keywords` | `keywords` or `ollama` |
| `OLLAMA_URL` | `http://localhost:11434` | Ollama server |
| `OLLAMA_MODEL` | `llama3.2` | Ollama model |
| `ATTACHMENT_DIR` | `attachments` | Where handlers save attachments |
| `STALE_MINUTES` | `30` | See crash recovery, section 8 |
| `LOG_LEVEL` | `INFO` | Logging level |

`Settings` is a frozen dataclass built by a `load_settings()` function.

## 5. Authentication (`auth.py`)

Define a `TokenProvider` protocol with `token() -> str`.

**DelegatedAuth** (default): signs in as the user.

1. `msal.PublicClientApplication` with a `msal.SerializableTokenCache` persisted to `TOKEN_CACHE`.
2. Scope `https://graph.microsoft.com/Mail.ReadWrite`, or `Mail.ReadWrite.Shared` when `MAILBOX` is set.
3. `token()` tries `acquire_token_silent` with the cached account first; otherwise runs the device code flow, printing `flow["message"]` to stdout.
4. Write the cache back only when `has_state_changed` is true. Set file permissions to owner only where the OS supports it.
5. MSAL contacts Microsoft in its constructor; create the MSAL app lazily on first `token()` call so tests and config validation run offline.

**AppAuth**: `msal.ConfidentialClientApplication` with client secret, scope `https://graph.microsoft.com/.default`, `acquire_token_for_client`. Also lazy.

Both raise a custom `AuthError` with Microsoft's `error_description` when no token is returned.

## 6. Mailbox abstraction (`mailbox.py`)

The processor must not know about Graph, so it can be tested with a fake and later extended to other backends.

```python
@dataclass(frozen=True)
class Message:
    id: str
    subject: str
    sender: str
    received: datetime
    body_text: str
    categories: tuple[str, ...]
    has_attachments: bool

class FlagStatus(Enum):
    NOT_FLAGGED = "notFlagged"
    FLAGGED = "flagged"
    COMPLETE = "complete"

class Mailbox(Protocol):
    def ensure_folder(self, name: str, parent_id: str | None) -> str: ...   # None means Inbox
    def fetch_unflagged(self, limit: int) -> list[Message]: ...
    def fetch_flagged_with_category(self, category: str, limit: int) -> list[Message]: ...
    def update(self, message_id: str, *, flag: FlagStatus | None = None,
               categories: list[str] | None = None, is_read: bool | None = None) -> None: ...
    def move(self, message_id: str, folder_id: str) -> str: ...            # returns new id
    def save_attachments(self, message: Message, target_dir: Path) -> list[Path]: ...
```

## 7. Graph implementation (`graph.py`)

`GraphMailbox(token_provider, mailbox: str | None, batch_size)`.

1. Base URL `https://graph.microsoft.com/v1.0/me` when no mailbox, else `/users/{mailbox}`.
2. One `requests.Session`. Header `Prefer: outlook.body-content-type="text"` so bodies arrive as plain text.
3. A single private `_request(method, path, **kwargs) -> dict` used by everything:
   1. Accepts relative paths or absolute URLs (for `@odata.nextLink`).
   2. Timeout 30 s.
   3. Retries on 429, 503, 504 up to 5 attempts, honoring `Retry-After`, else exponential backoff.
   4. Retries once on 401 after forcing a fresh token.
   5. Raises a custom `GraphError` with status code and Graph error message otherwise.
   6. Returns `{}` for empty bodies (204).
4. `fetch_unflagged`: `GET /mailFolders/inbox/messages` with `$filter=flag/flagStatus eq 'notFlagged'`, `$select=id,subject,from,receivedDateTime,categories,body,hasAttachments`, `$top=batch_size`. Map to `Message`.
5. `fetch_flagged_with_category`: same endpoint, `$filter=flag/flagStatus eq 'flagged' and categories/any(c:c eq 'Processing')`. If Graph rejects the combined filter, filter on flag status only and check the category in Python. Add a test for both paths.
6. `ensure_folder`: look up child folder by `displayName` (escape single quotes by doubling), create if missing. Cache resolved ids in memory.
7. `update`: one `PATCH /messages/{id}` with only the given fields (`flag.flagStatus`, `categories`, `isRead`).
8. `move`: `POST /messages/{id}/move` with `destinationId`; return the new id.
9. `save_attachments`: `GET /messages/{id}/attachments`; save only `#microsoft.graph.fileAttachment` items, base64 decode `contentBytes`. Target folder `<target_dir>/<yyyymmdd_HHMMSS>_<safe subject>` (truncate to 120 chars). Sanitize file names for Windows (`<>:"/\|?*` and control chars). Avoid overwriting by suffixing `_1`, `_2`. Attachments larger than 3 MB come without `contentBytes`; fetch those with `GET /messages/{id}/attachments/{attId}/$value`.

## 8. Processor (`processor.py`)

Constants: `PROCESSING = "Processing"`, `FAILED = "Failed"`. "Own categories" are these two plus all topic names. Always preserve categories the user set and only add or remove own categories.

`Processor(mailbox, classifier, handlers, settings)`:

1. `setup()`: ensure `TARGET_FOLDER` under Inbox, then one subfolder per topic. Store `topic -> folder_id`.
2. `process_message(message) -> bool`:
   1. `update(flag=FLAGGED, categories=user + [PROCESSING])`.
   2. Inside one `try`: classify, build a `HandlerContext`, call the handler.
   3. Success: `update(is_read=True, flag=COMPLETE, categories=user + [topic])`, then `move` to the topic folder.
   4. Failure (any `Exception`): log with traceback, `update(categories=user + [FAILED])`, flag stays FLAGGED.
   5. If the final update or move itself fails, log it and count the message as failed; do not crash the loop.
3. `run_once() -> RunStats`: fetch unflagged in batches, process each, fetch again until an empty batch. Handled mail leaves the Inbox and failed mail is flagged, so this terminates. Add a safety cap of 1000 messages per run.
4. `recover_stale()`: at the start of each run, find messages that are flagged with `Processing` and received more than `STALE_MINUTES` ago (these are left over from a crash). Reset them: remove `Processing`, set flag to NOT_FLAGGED, so they get picked up again. Log each one.
5. `run_forever(poll_seconds)`: `setup()`, then loop `recover_stale()` + `run_once()` + sleep. Stop cleanly on Ctrl+C, finishing the current message first. A Graph or network error in one cycle is logged and the loop continues after the sleep.

`RunStats` dataclass: handled, failed, per topic counts. Log a summary line per cycle.

## 9. Topics and classifiers

`Topic` enum values are the display names: `Invoice`, `New policy`, `Compare policy`, `Q&A`, `Other`. These names are used for categories and folder names.

`Classifier` protocol: `classify(message: Message) -> Topic`.

**KeywordClassifier** (default): lowercase subject plus first 3000 chars of body. Ordered rules, first match wins. Compare policy is checked before New policy because comparison mails also mention "policy". Keywords in English, Danish, Dutch and German:

1. Invoice: invoice, credit note, payment due, faktura, kreditnota, factuur, creditnota, rechnung, gutschrift
2. Compare policy: compare, comparison, difference, old policy, previous policy, sammenlign, forskel, gamle police, vergelijk, verschil, oude polis, vergleich, unterschied, alte police
3. New policy: new policy, policy, police, polis, polizze, vilkår, voorwaarden, bedingungen
4. Q&A: question, spørgsmål, vraag, frage, "?"
5. Otherwise Other

Keep the rules as data (a list of `(Topic, list[str])`) so they are easy to extend. Use word boundary regex for single words so "police" does not match "policeman" style false positives; plain substring for multi word phrases and "?".

**OllamaClassifier**: `POST {OLLAMA_URL}/api/generate` with `stream: false`, `options.temperature: 0`, timeout 120 s. Prompt lists the five topics with one line descriptions, says the email may be in English, Danish, Dutch or German, and asks for only the topic name. The email goes inside `<email>` tags. Normalize the answer (strip whitespace and trailing period, case insensitive match on topic values). On any error or unknown answer, log a warning and fall back to KeywordClassifier.

Factory `build_classifier(settings)` picks by `CLASSIFIER`.

## 10. Handlers

`HandlerContext` dataclass: `message`, `mailbox`, `settings`, `attachment_dir` (already topic specific, e.g. `attachments/invoice`).

Handler signature: `(ctx: HandlerContext) -> None`. Raise to signal failure.

Registry `HANDLERS: dict[Topic, Handler]` in `handlers/__init__.py`. At import, assert every Topic has a handler.

Implement as stubs that log what they received; business logic is out of scope:

1. invoice: save attachments, log count. TODO for extracting invoice number, amount, due date.
2. new_policy: save attachments, log count. TODO for parsing and storing.
3. compare_policy: save attachments, log count. TODO for comparing with the old policy.
4. qa: log subject and sender. TODO for answering.
5. other: log only.

## 11. CLI (`__main__.py`)

Subcommands via `argparse` subparsers (no option flags needed for the basics):

1. `python -m mail_router login`: run auth once (device code if needed) and print the signed in account. Exit 0 on success.
2. `python -m mail_router once`: setup, recover stale, process everything once, print stats, exit. Exit code 1 if any message failed.
3. `python -m mail_router run`: run forever with `POLL_SECONDS`.
4. `python -m mail_router classify <file>`: read a `.eml` or `.txt` file and print the topic. Useful for tuning keywords without touching the mailbox.

Also expose a console script `mail_router` in `pyproject.toml`.

## 12. Logging

Standard library logging, format `%(asctime)s %(levelname)s %(name)s %(message)s`. Level from `LOG_LEVEL`. One logger per module.

## 13. Tests

All tests run offline. Target 90% coverage of `processor.py`, `classifiers`, `graph.py`.

1. `FakeMailbox` in `tests/fakes.py`: in memory folders and messages, implements the protocol, records calls. Supports injecting failures on `update` or `move`.
2. Processor tests:
   1. Successful message: flagged first, then read, complete, topic category, moved to correct folder.
   2. User categories are preserved; stale own categories are replaced.
   3. Handler raises: stays in Inbox, flagged, `Failed` category, loop continues with next message.
   4. Move fails after a successful handler: counted as failed, no crash.
   5. `run_once` terminates when every message fails.
   6. `recover_stale` resets only old `Processing` messages.
   7. Read and unread unflagged messages are both picked up; flagged ones are ignored.
3. Keyword tests: one email per topic in each of the four languages, rule order (a comparison mail mentioning "policy" goes to Compare policy), word boundaries.
4. Ollama tests with `responses`: valid answer, answer with period and different case, unknown answer falls back, connection error falls back.
5. Graph tests with `responses`: filter and select params, pagination is not used blindly, 429 with `Retry-After` is retried (patch `time.sleep`), 401 triggers one token refresh, folder lookup escapes quotes, folder created when missing, attachment saving including large attachment path and name sanitizing.
6. Config tests: missing client id, app mode without secret or mailbox.
7. Auth tests: MSAL is not contacted at construction; silent token used when cached (mock msal).
8. A test that parses every module with `ast` and fails if any function has more than one `return` statement. This enforces constraint 2.5.

## 14. README

Short and practical, no dashes in prose:

1. What it does (the flow in section 1).
2. Azure setup, free: create app registration, add delegated `Mail.ReadWrite` (plus `Mail.ReadWrite.Shared` for shared mailboxes), enable "Allow public client flows", copy the client id. Note that some tenants require an admin to click "Grant admin consent". App mode: application permission `Mail.ReadWrite`, admin consent, client secret, and recommend restricting it to one mailbox with an Exchange Application Access Policy or RBAC for Applications.
3. Install and first run: copy `.env.example` to `.env`, `python -m mail_router login`, then `once`, then `run`.
4. Optional Ollama: install Ollama, `ollama pull llama3.2`, set `CLASSIFIER=ollama`.
5. How to add a topic: add enum value, keyword rule, handler, register it.
6. Operating notes: failed mails are flagged with `Failed` in the Inbox; clear the flag to retry. First run processes every unflagged mail already in the Inbox, so try a test mailbox first. Manually flagged mails are ignored by design.

## 15. Milestones

Build in this order. Each milestone ends with `pytest`, `ruff check .` and `mypy src` passing.

1. **Skeleton:** pyproject, layout, config, logging, Topic enum, Message and Mailbox protocol, FakeMailbox, the single return `ast` test.
2. **Classifiers:** keyword classifier and tests, Ollama classifier and tests, `classify` CLI command.
3. **Processor:** processor with handler stubs and registry, all processor tests against FakeMailbox.
4. **Graph:** auth and GraphMailbox with HTTP tests, `login`, `once`, `run` commands.
5. **Polish:** README, `.env.example`, coverage check, final review of constraints 2.5 and 2.6 across all files.

## 16. Out of scope

1. Real business logic inside handlers.
2. Sending replies or emails.
3. Webhooks / Graph change notifications (polling is enough for now; keep the processor independent of how it is triggered so this can be added later).
4. Running as a Windows service or container (mention in README as a next step only).

## 17. Definition of done

1. All milestones complete, all checks green.
2. `python -m mail_router classify sample.eml` works offline.
3. With a real app registration, `login` then `once` processes a test mail end to end: flagged, categorized, moved to `Processed/<Topic>`.
4. No function has more than one `return`. No dashes in comments, docstrings, README or log messages.
