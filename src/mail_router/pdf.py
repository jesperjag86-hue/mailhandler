"""PDF to text, so the classifier can read the attachments.

Engine "liteparse" uses LiteParse from LlamaIndex: it runs locally, needs no API
key and costs nothing. Install it with the "ai" extra. Engine "none" skips
parsing, and the classifier sees only the attachment names.
"""

import hashlib
import logging
from typing import Any, Protocol

from hyperparams import ParseParams

log = logging.getLogger(__name__)


class PdfParseError(Exception):
    """A PDF could not be turned into text."""


class PdfParser(Protocol):
    """Turns PDF bytes into text."""

    def parse(self, data: bytes) -> str:
        """Return the text of the PDF."""
        ...


class NoParser:
    """Used when parsing is switched off."""

    def parse(self, data: bytes) -> str:
        """Return no text."""
        return ""


class LiteParseParser:
    """Local parsing with LiteParse. Results are cached by content hash."""

    def __init__(self, params: ParseParams, factory: Any = None) -> None:
        self._params = params
        self._factory = factory
        self._parser: Any = None
        self._cache: dict[str, str] = {}

    def _client(self) -> Any:
        if self._parser is None:
            factory = self._factory
            if factory is None:
                try:
                    from liteparse import LiteParse
                except ImportError as exc:
                    raise PdfParseError('liteparse is not installed: pip install -e ".[ai]"') from exc
                factory = LiteParse
            self._parser = factory(
                ocr_enabled=self._params.ocr,
                ocr_language=self._params.ocr_language,
                output_format=self._params.output_format,
                max_pages=self._params.max_pages,
                dpi=self._params.dpi,
                quiet=True,
            )
        return self._parser

    def parse(self, data: bytes) -> str:
        """Parse the PDF, or return the cached text for the same bytes."""
        key = hashlib.sha256(data).hexdigest()
        if key not in self._cache:
            try:
                result = self._client().parse(data)
            except PdfParseError:
                raise
            except Exception as exc:
                raise PdfParseError(f"LiteParse failed: {type(exc).__name__}: {exc}") from exc
            text = str(getattr(result, "text", "") or "")
            log.debug("Parsed a PDF of %d bytes into %d characters", len(data), len(text))
            self._cache[key] = text
        return self._cache[key]


def build_parser(params: ParseParams) -> PdfParser:
    """Pick the parser for ParseParams.engine."""
    parser: PdfParser
    if params.engine == "liteparse":
        parser = LiteParseParser(params)
    elif params.engine == "none":
        parser = NoParser()
    else:
        raise ValueError(f"Unknown parse engine {params.engine!r}: use 'liteparse' or 'none'")
    return parser
