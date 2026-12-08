"""Hyperparameters: one frozen class per step; the defaults are the values used.

Parsing: LiteParse from LlamaIndex, local and free, no API key. Classification:
Gemini (GEMINI_API_KEY in .env). With a key from a Google project without billing
this runs on Gemini's free tier. Free tier prompts and responses may be used by
Google to improve its products and read by human reviewers; Google says not to
send confidential or personal data there. Use a paid key for real customer mail.

Edit the defaults here to tune the router. Secrets and addresses stay in .env.
"""

from dataclasses import dataclass, field

TOPIC_NAMES = ("Invoice", "New policy", "Compare policy", "Q&A", "Other")


@dataclass(frozen=True)
class ParseParams:
    engine: str = "liteparse"  # "liteparse" (local) or "none" (classify on the mail text only)
    ocr: bool = True  # OCR for scanned PDFs; text layer PDFs do not need it
    ocr_language: str = "eng+dan"  # Tesseract codes, joined with "+"
    output_format: str = "text"  # "text" or "markdown"
    max_pages: int = 3  # the first pages are enough to tell what a document is
    dpi: int = 150
    max_chars_per_pdf: int = 4000  # parsed text sent to the classifier, per PDF


@dataclass(frozen=True)
class ClassifyParams:
    provider: str = "gemini"  # "gemini", "ollama" or "keywords"; CLASSIFIER in .env overrides it
    # Free tier 15 RPM / 500 per day. Gemma models also work: their JSON is read
    # from the reply text instead of JSON mode.
    model: str = "gemini-3.5-flash-lite"
    ollama_model: str = "llama3.2"  # used when provider is "ollama"
    temperature: float = 0.0
    body_chars: int = 3000  # mail body sent to the model
    # Below this confidence the mail goes to Other, so a person routes it
    # (the Horizon plan: never guess).
    min_confidence: float = 0.6
    # What to do when the model cannot be reached or answers nonsense:
    # "keywords" (the keyword rules decide) or "other" (a person decides).
    fallback: str = "keywords"
    system_prompt: str = """\
You route incoming email for an insurance broker. Pick exactly one topic:

- Invoice: an invoice, credit note, premium invoice or payment reminder to be booked. Goes to HIRO.
- New policy: a new or changed insurance policy, policy schedule or terms to be registered. Goes to HIPPO.
- Compare policy: a renewal or an old and a new version of the same policy that must be compared. Usually two policy PDFs. Goes to HORSE.
- Q&A: a customer asks a question, for example whether they are covered. Usually no attachment. Goes to HARE.
- Other: anything else (newsletters, meetings, spam, internal mail), or when you cannot tell.

The mail and its PDFs may be in English, Danish, Dutch or German. The attachments
decide more than the subject: a mail saying "see attached" with an invoice PDF is an Invoice.

Return:
- topic: one of the topic names above, exactly as written.
- confidence: from 0 to 1, how sure you are.
- reason: one short sentence, in English, without personal data.
"""
    prompt: str = """\
<email>
From: {sender}
To: {to}
Subject: {subject}

{body}
</email>
<attachments>
{attachments}
</attachments>"""  # {sender} {to} {subject} {body} {attachments} are filled in


@dataclass(frozen=True)
class RunSettings:
    # Requests per minute per model, at or below your free tier limits
    # (Google AI Studio shows them under rate limits). One call per mail.
    llm_requests_per_minute: dict[str, float] = field(
        default_factory=lambda: {
            "gemini-3.5-flash-lite": 15,
            "gemini-3.1-flash-lite": 15,
            "gemma-4-31b-it": 10,
        }
    )
    llm_default_requests_per_minute: float = 10.0  # models not listed above
    llm_retries: int = 5  # retries with growing waits on 429 and server errors


@dataclass(frozen=True)
class RouterConfig:
    parse: ParseParams = field(default_factory=ParseParams)
    classify: ClassifyParams = field(default_factory=ClassifyParams)
    run: RunSettings = field(default_factory=RunSettings)
