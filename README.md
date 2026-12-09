# Mail router

A small Python service that watches an Outlook mailbox, sorts each mail into a topic with a language model, Mistral by default (reading the PDF attachments with LiteParse), hands it to the right Horizon AI app, and files it in a topic folder.

It reads Outlook style `.eml` files from a folder (`LOCAL_MAILBOX_DIR`). No Microsoft account needed; the `samples` command makes test mails.

## What it does

1. Picks up every **unflagged** mail in the Inbox, read or unread.
2. Flags it and adds the category `Processing`, so it is visibly in progress and never picked up twice.
3. Classifies it as `Invoice`, `New policy`, `Compare policy`, `Q&A` or `Other`.
4. Runs the handler for that topic.
5. On success: marks it read, sets the flag to complete, replaces `Processing` with the topic name and moves it to `Inbox/Processed/<Topic>`.
6. On failure: leaves it in the Inbox, still flagged, with the category `Failed`, and logs the error. It is skipped until a person clears the flag, which acts as "retry".

Categories you set yourself are always kept.

## Quick start

```bash
pip install -e ".[ai,dev]"       # ai adds the Gemini SDK and LiteParse (Mistral needs no SDK)
cp .env.example .env             # set MISTRAL_API_KEY (free key from console.mistral.ai)
python -m mail_router samples    # 12 Outlook style mails with PDFs in data/mailbox/Inbox
python -m mail_router evaluate   # classify them and show the accuracy, nothing is moved
python -m mail_router once       # process them: categories, flags, folders, Horizon
```

The local mailbox is plain folders: new mail in `data/mailbox/Inbox`, filed mail in `data/mailbox/Inbox/Processed/<Topic>`. Flags, categories and read state are kept in `data/mailbox/state.json`, like Outlook keeps them outside the message. You can also drop `.eml` files exported from Outlook into `data/mailbox/Inbox`. To start over, delete the `data/mailbox` folder and run `samples` again.

## Classification and hyperparameters

All tuning lives in `hyperparams.py` in the project root, one frozen class per step, in the same style as HIRO. The defaults are the values used.

| Class | Controls |
|---|---|
| `ParseParams` | LiteParse: OCR on or off, OCR languages, pages per PDF, DPI, how much PDF text reaches the model |
| `ClassifyParams` | provider (`mistral`, `gemini`, `ollama`, `keywords`), the model for each, system prompt, prompt template, temperature, minimum confidence, fallback |
| `RunSettings` | requests per minute per model (stay under the free tier), retries |

How a mail is classified with a language model (Mistral or Gemini):

1. Every PDF attachment is turned into text by LiteParse, locally and for free. Only the first pages are read.
2. The model gets sender, recipient, subject, body, the attachment names and the parsed PDF text, and returns a topic, a confidence and a reason.
3. Below `min_confidence` the mail becomes Other, so a person routes it (the Horizon plan says never guess).
4. If the model cannot be reached or answers nonsense, `fallback` decides: the keyword rules, or Other.

`CLASSIFIER` in `.env` overrides the provider for a quick switch, for example `CLASSIFIER=keywords python -m mail_router evaluate`.

### Mistral (the default)

`provider = "mistral"` uses `mistral_model`, by default `ministral-3b-latest`, Mistral's smallest model. Get a free key on [console.mistral.ai](https://console.mistral.ai) (the Experiment plan: no card, a verified phone number) and put it in `.env` as `MISTRAL_API_KEY`. The router calls the chat completions API over plain HTTP with structured output, so the reply always has the topic JSON. Rate limits are low on the free plan: set the requests per minute for your key in `RunSettings.llm_requests_per_minute`; 429 replies are retried with growing waits. For better accuracy, try `ministral-8b-latest` or `mistral-small-latest`.

To go back to Gemini, set `provider = "gemini"` (model in `gemini_model`, key in `GEMINI_API_KEY`).

On both free tiers the provider may use prompts and replies to improve its models (Mistral lets you opt out in the console). Use free keys only for test mails like the samples, and a paid key for real customer mail.

## Working with Horizon

The router is the real mailbox version of the mail handler described in the Horizon project (`docs/plans/mail-handler-plan.md`). Each topic maps to one Horizon AI app:

| Topic | Goes to | What is sent |
|---|---|---|
| Invoice | HIRO | each PDF attachment as its own task |
| New policy | HIPPO | each PDF attachment as its own task |
| Compare policy | HORSE | exactly two PDFs as one task, old first |
| Q&A | HARE | the mail itself as a `.txt` file |
| Other | a person | nothing; Horizon shows it in Failure as "needs routing" |

**Hand over.** Files go to the app's `POST /inbox` with `Authorization: Bearer <INBOX_TOKEN>` and a mail note (`mail_id`, sender, subject, and received time). Before anything is sent, every target app must answer its `/health` check, so a mail is never half delivered. Only real PDFs up to 30 MB are sent.

**The board.** With `HORIZON_URL` and `HORIZON_API_KEY` (the key of the `MAIL` app) set, every mail gets a card `mail-<mail_id>`:

1. `RECEIVED`, then `PROCESSING` when the router picks it up. This is sent before the hand over, so the app can take the card over.
2. Routed: nothing more is sent. The app that got the files takes the card on to Staging, Running and Ready.
3. Other, a failing handler, or a topic whose app is not configured: `FAILED` with the reason, so a person picks it up.

Calls to Horizon go through a small outbox file (`HORIZON_OUTBOX`). If Horizon is down the router keeps working and sends the calls later, in order. If a mail was routed before its card reached Horizon, the unsent card is dropped, because the app made its own.

Horizon and the app inboxes are optional. A topic without a configured app keeps its attachments under `ATTACHMENT_DIR/<topic>` instead.

## Running

Python 3.11 or newer.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[ai,dev]"
cp .env.example .env
python -m mail_router once       # process the Inbox once; exit code 1 if any mail failed
python -m mail_router run        # keep polling every POLL_SECONDS; Ctrl+C stops after the current mail
```

To tune keywords without touching a mailbox:

```bash
python -m mail_router classify sample.eml
```

### Together with Horizon

Horizon runs the router as its `mailhandler` container: `make up` or `make dev` in the Horizon project builds this folder (`MAILHANDLER_PROJECT_DIR` in `horizon/deploy/docker/.env`, default `../mailhandler`) and starts it next to the apps. The container:

1. mounts this folder's `data` as its mailbox, so a mail dropped into `data/mailbox/Inbox` is routed within `MAIL_POLL_SECONDS` (10 by default),
2. reads `MISTRAL_API_KEY`, `GEMINI_API_KEY`, `CLASSIFIER` and the other keys from this folder's `.env`,
3. gets the Horizon address, the `MAIL` key, `INBOX_TOKEN` and the app inboxes from Horizon, which win over `.env`.

In demo mode it also answers Horizon's demo bar on port 8004 (`HTTP_PORT`). **Reset demo** empties the mailbox; then the mails in `data/demo_mails` arrive in the Inbox again one at a time, each as a new mail, one every `DEMO_ARRIVAL_SECONDS`. Each mail shows in Horizon's Mailbox column as soon as it arrives, waits there at least `PICKUP_SECONDS`, and stays in Processing at least `PROCESSING_SECONDS`, one mail at a time, so the board shows them going through. **New task now** puts one random demo mail in the Inbox, and **Pause** stops picking up mail after the current one. Put the mails you want to show in `data/demo_mails`.

Follow it with `make logs s=mailhandler` in the Horizon project. Do not run `once` or `run` here at the same time, or two routers work on one mailbox.

To run it by hand against Horizon instead, set in `.env`:

```
HORIZON_URL=http://localhost:3000
HORIZON_API_KEY=<MAIL_API_KEY from horizon/deploy/docker/.env>
INBOX_TOKEN=<INBOX_TOKEN from horizon/deploy/docker/.env>
HIPPO_INBOX=http://localhost:8002/inbox
HORSE_INBOX=http://localhost:8003/inbox
HARE_INBOX=http://localhost:8005/inbox
```

and stop the container first (`docker compose stop mailhandler` in Horizon). HIRO's inbox is not published outside Docker.

## Optional: Ollama classifier

1. Install Ollama from ollama.com.
2. `ollama pull llama3.2` (or set `ollama_model` in `hyperparams.py`).
3. Set `CLASSIFIER=ollama`.

Ollama reads only the mail text, not the PDFs. If it is unreachable or gives an answer that is not a topic, the keyword classifier decides instead.

## Adding a topic

1. Add the value to `Topic` in `topics.py`. The value is the category and folder name.
2. Add the name to `TOPIC_NAMES` and describe it in the system prompt in `hyperparams.py`, add a keyword rule in `classifiers/keywords.py`, and a line in `TOPIC_DESCRIPTIONS` in `classifiers/ollama.py`.
3. Write a handler in `handlers/`, taking a `HandlerContext`.
4. Register it in `HANDLERS` in `handlers/__init__.py`, and in `TOPIC_APP` if it goes to a Horizon app. Import fails if a topic has no handler.

## Operating notes

1. Failed mails stay in the Inbox, flagged, with the category `Failed`. Fix the cause and clear the flag to retry.
2. The first run processes **every** unflagged mail already in the Inbox. Try a test mailbox first.
3. Mails you flag by hand are ignored by design.
4. If the service stops while a mail is in progress, the mail keeps the `Processing` category. After `STALE_MINUTES` the next run resets it and picks it up again.
5. If filing in Outlook fails after the files reached an app, the mail is marked `Failed`. Check the app before clearing the flag, or the files are handed over twice.
6. Tokens, secrets and mail bodies are never logged. Subjects and sender addresses are logged at INFO.

## Development

```bash
pytest --cov=mail_router
ruff check .
mypy src
```

All tests run offline. `tests/test_style.py` also enforces two house rules: every function has a single `return` at its end, and comments, docstrings and this README use no dashes.

## Next steps

Running as a Windows service, and a virus scan before the hand over. The `Dockerfile` here is what Horizon runs.
