from typing import Any, ClassVar

import pytest

from hyperparams import ParseParams
from mail_router.pdf import LiteParseParser, NoParser, PdfParseError, build_parser
from mail_router.samples import make_pdf


class FakeLiteParse:
    made: ClassVar[list[dict[str, Any]]] = []

    def __init__(self, **options: Any) -> None:
        FakeLiteParse.made.append(options)
        self.calls = 0

    def parse(self, data: bytes) -> Any:
        self.calls += 1
        if data == b"bad":
            raise RuntimeError("corrupt")
        return type("Result", (), {"text": f"text of {len(data)} bytes"})()


def test_options_and_cache() -> None:
    parser = LiteParseParser(ParseParams(ocr=False, max_pages=2), factory=FakeLiteParse)
    assert parser.parse(b"abc") == "text of 3 bytes"
    assert parser.parse(b"abc") == "text of 3 bytes"
    options = FakeLiteParse.made[-1]
    assert options["ocr_enabled"] is False
    assert options["max_pages"] == 2
    assert options["output_format"] == "text"


def test_errors_are_wrapped() -> None:
    with pytest.raises(PdfParseError, match="corrupt"):
        LiteParseParser(ParseParams(), factory=FakeLiteParse).parse(b"bad")


def test_build_parser() -> None:
    assert isinstance(build_parser(ParseParams()), LiteParseParser)
    assert isinstance(build_parser(ParseParams(engine="none")), NoParser)
    assert NoParser().parse(b"x") == ""
    with pytest.raises(ValueError, match="Unknown parse engine"):
        build_parser(ParseParams(engine="magic"))


def test_real_liteparse_reads_generated_pdf() -> None:
    pytest.importorskip("liteparse")
    text = LiteParseParser(ParseParams(ocr=False)).parse(make_pdf(["Faktura 2026-1042", "Løsøre og varelager"]))
    assert "Faktura 2026-1042" in text
    assert "Løsøre" in text
