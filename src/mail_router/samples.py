"""Sample mails in the format Outlook exports (.eml), with PDF attachments.

Each sample carries the topic it should get in the header named by EXPECTED_HEADER, so
the evaluate command can measure the classifier. The classifier never sees
that header: it only reads sender, recipients, subject, body and attachments.
Some samples are vague on purpose ("see attached"), so only the PDF tells.
All names, companies and numbers are made up.
"""

import base64
import hashlib
import os
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime
from html import escape
from pathlib import Path

EXPECTED_HEADER = "X-Expected-Topic"


def make_pdf(lines: list[str]) -> bytes:
    """A small one page PDF with a text layer, in Helvetica."""

    def literal(text: str) -> str:
        raw = text.encode("cp1252", errors="replace").decode("latin-1")
        return "(" + raw.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"

    body = "BT /F1 11 Tf 15 TL 56 790 Td\n" + "\n".join(f"{literal(line)} Tj T*" for line in lines) + "\nET"
    stream = body.encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


@dataclass(frozen=True)
class Sample:
    """One sample mail."""

    slug: str
    expected: str
    sender_name: str
    sender: str
    subject: str
    body: str
    language: str = "da-DK"
    to: str = "ai@company.test"
    pdfs: dict[str, list[str]] = field(default_factory=dict)


def _invoice(issuer: str, number: str, customer: str, lines: list[str], total: str, due: str) -> list[str]:
    return [issuer, "", f"FAKTURA / INVOICE  {number}", f"Kunde / Customer: {customer}", "", *lines, "",
            f"Total inkl. moms / Total incl. VAT: {total}", f"Forfaldsdato / Due date: {due}",
            "Betaling til konto 1234 5678901, reference " + number]


def _policy(insurer: str, number: str, holder: str, year: str, cover: list[str]) -> list[str]:
    return [insurer, "", f"POLICE / POLICY SCHEDULE  nr. {number}", f"Forsikringstager: {holder}",
            f"Forsikringsperiode: 01.01.{year} til 31.12.{year}", "", "Dækninger / Covers:", *cover, "",
            "Forsikringsbetingelser nr. 2026.1 gælder for denne police."]


SAMPLES: list[Sample] = [
    Sample(
        "faktura_nordlys", "Invoice", "Nordlys Kontorartikler", "faktura@nordlys.test",
        "Faktura 2026-1042", "Hej\n\nHermed faktura for november.\n\nVenlig hilsen\nNordlys Kontorartikler",
        pdfs={"Faktura_2026-1042.pdf": _invoice("Nordlys Kontorartikler ApS", "2026-1042", "Company A/S",
              ["Kopipapir A4, 40 pakker    1.960,00", "Toner sort, 4 stk          2.480,00"], "5.550,00 DKK",
              "15.12.2026")},
    ),
    Sample(
        "documents_fjordtech", "Invoice", "Fjordtech Billing", "billing@fjordtech.test",
        "Documents for your records", "Hello,\n\nPlease see attached.\n\nKind regards\nFjordtech", "en-GB",
        pdfs={"FT-88213.pdf": _invoice("Fjordtech Ltd", "FT-88213", "Company A/S",
              ["Cloud hosting, November     EUR 1,200.00", "Support hours, 6 h          EUR   540.00"],
              "EUR 2,175.00", "31.12.2026")},
    ),
    Sample(
        "rechnung_kobberkilde", "Invoice", "Kobberkilde GmbH", "rechnungen@kobberkilde.test",
        "Rechnung RE-5521", "Sehr geehrte Damen und Herren,\n\nanbei unsere Rechnung.\n\nMit freundlichen Grüßen",
        "de-DE",
        pdfs={"RE-5521.pdf": ["Kobberkilde GmbH", "", "RECHNUNG RE-5521", "Kunde: Company A/S",
              "Wartung Serverraum         EUR 980,00", "MwSt. 19%                  EUR 186,20",
              "Gesamtbetrag               EUR 1.166,20", "Zahlbar bis 20.12.2026"]},
    ),
    Sample(
        "nieuwe_polis", "New policy", "Polder Verzekeringen", "polis@insurer.test",
        "Uw nieuwe polis", "Beste klant,\n\nIn de bijlage vindt u uw nieuwe polis en de voorwaarden.\n\nMet vriendelijke groet",
        "nl-NL",
        pdfs={"Polis_PV-30017.pdf": ["Polder Verzekeringen N.V.", "", "POLISBLAD nr. PV-30017",
              "Verzekeringnemer: Bakken Transport B.V.", "Looptijd: 01.01.2027 tot 31.12.2027",
              "Dekking: Wagenpark, 12 voertuigen, WA + Casco", "Eigen risico: EUR 1.000 per schade",
              "Premie per jaar: EUR 18.400"]},
    ),
    Sample(
        "dokumenter_nordhav", "New policy", "Nordhav Forsikring", "erhverv@broker.test",
        "Dokumenter", "Hej\n\nSe vedhæftede.\n\nMvh\nNordhav", "da-DK",
        pdfs={"NH-778120.pdf": _policy("Nordhav Forsikring A/S", "778120", "Mortensen El ApS", "2027",
              ["Bygning, Industrivej 4, 7100 Vejle   sum 12.500.000 kr.",
               "Løsøre og varelager                 sum  3.000.000 kr.",
               "Erhvervsansvar                      sum 10.000.000 kr.", "Selvrisiko: 10.000 kr."])},
    ),
    Sample(
        "fornyelse_mortensen", "Compare policy", "Nordhav Forsikring", "fornyelse@insurer.test",
        "Fornyelse af erhvervsforsikring 2027",
        "Hej\n\nVedhæftet er jeres nuværende police og tilbuddet på fornyelsen. Kan I gennemgå ændringerne?\n\nMvh",
        "da-DK",
        pdfs={
            "Police_778120_2026.pdf": _policy("Nordhav Forsikring A/S", "778120", "Mortensen El ApS", "2026",
                                              ["Bygning   sum 12.000.000 kr.", "Selvrisiko: 5.000 kr.",
                                               "Præmie: 48.200 kr."]),
            "Police_778120_2027.pdf": _policy("Nordhav Forsikring A/S", "778120", "Mortensen El ApS", "2027",
                                              ["Bygning   sum 12.500.000 kr.", "Selvrisiko: 10.000 kr.",
                                               "Undtaget: oversvømmelse fra vandløb", "Præmie: 52.100 kr."]),
        },
    ),
    Sample(
        "renewal_two_versions", "Compare policy", "Harbour Broking", "renewals@broker.test",
        "Renewal terms", "Hi,\n\nAttached are last year's schedule and the renewal schedule.\n\nThanks", "en-GB",
        pdfs={
            "schedule_old.pdf": _policy("Harbour Insurance plc", "HB-4410", "Fjallgren Foods Ltd", "2026",
                                        ["Property damage  GBP 4,000,000", "Excess GBP 2,500"]),
            "schedule_new.pdf": _policy("Harbour Insurance plc", "HB-4410", "Fjallgren Foods Ltd", "2027",
                                        ["Property damage  GBP 4,400,000", "Excess GBP 5,000",
                                         "Cyber cover removed"]),
        },
    ),
    Sample(
        "spoergsmaal_vandskade", "Q&A", "Anne Holm", "anne.holm@kunde.test",
        "Vandskade i kælderen", "Hej\n\nVi har fået vand i kælderen efter skybruddet i nat. "
        "Er vi dækket af vores husforsikring, og hvad skal vi gøre nu?\n\nVenlig hilsen\nAnne Holm",
        to="questions@company.test",
    ),
    Sample(
        "covered_abroad", "Q&A", "Peter Smith", "peter.smith@kunde.test",
        "Travel next month", "Hello,\n\nI am going to Spain for three weeks next month. "
        "Does my policy cover medical costs there, or do I need extra travel insurance?\n\nBest, Peter",
        "en-GB",
    ),
    Sample(
        "julefrokost", "Other", "HR", "hr@company.test",
        "Julefrokost fredag", "Hej alle\n\nHusk julefrokosten fredag kl. 12 i kantinen. Tilmelding senest onsdag.\n\nHR",
    ),
    Sample(
        "newsletter", "Other", "InsurTech Weekly", "news@halcyon-data.test",
        "This week in insurance tech", "Top stories: AI in claims handling, a new open data standard for "
        "brokers, and our webinar on December 18. Unsubscribe at any time.", "en-GB",
    ),
    Sample(
        "agenda_pdf", "Other", "Lars Bakken", "lars@bakken.test",
        "Ref. møde torsdag", "Hej\n\nHer er dagsordenen til torsdag.\n\nLars", "da-DK",
        pdfs={"Dagsorden.pdf": ["Dagsorden, kvartalsmøde", "1. Velkomst", "2. Status på samarbejdet",
                                "3. Planer for 2027", "4. Eventuelt"]},
    ),
]


def build_eml(sample: Sample, sent: datetime) -> bytes:
    """An .eml file with the headers and structure Outlook produces."""
    mail = EmailMessage()
    mail["From"] = Address(sample.sender_name, addr_spec=sample.sender)
    mail["To"] = Address("AI indbakke", addr_spec=sample.to)
    mail["Subject"] = sample.subject
    mail["Thread-Topic"] = sample.subject
    seed = hashlib.sha1(sample.slug.encode()).digest()
    mail["Thread-Index"] = base64.b64encode(b"\x01\xdb" + seed[:20]).decode()
    mail["Date"] = format_datetime(sent)
    mail["Message-ID"] = f"<{uuid.uuid4().hex.upper()}@AM0PR03MB.eurprd03.prod.outlook.test>"
    mail["Accept-Language"] = f"{sample.language}, en-US"
    mail["X-MS-Has-Attach"] = "yes" if sample.pdfs else ""
    mail["X-MS-TNEF-Correlator"] = ""
    mail["X-MS-Exchange-Organization-SCL"] = "1"
    mail[EXPECTED_HEADER] = sample.expected
    mail.set_content(sample.body + "\n")
    paragraphs = "".join(f'<p class="MsoNormal">{escape(line) or "&nbsp;"}</p>' for line in sample.body.split("\n"))
    mail.add_alternative(
        '<html><head><meta http-equiv="Content-Type" content="text/html; charset=utf-8"></head>'
        f'<body lang="{sample.language}"><div class="WordSection1">{paragraphs}</div></body></html>',
        subtype="html",
    )
    for name, lines in sample.pdfs.items():
        mail.add_attachment(make_pdf(lines), maintype="application", subtype="pdf", filename=name)
    # Set last: building the MIME structure moves Content headers to the parts.
    mail["Content-Language"] = sample.language
    return bytes(mail)


def write_samples(inbox: Path, samples: list[Sample] | None = None) -> list[Path]:
    """Write the samples into the Inbox folder, oldest first by file time."""
    inbox.mkdir(parents=True, exist_ok=True)
    chosen = SAMPLES if samples is None else samples
    now = datetime.now(UTC)
    stamp = now.strftime("%Y%m%d_%H%M%S")
    written: list[Path] = []
    for number, sample in enumerate(chosen):
        sent = now - timedelta(minutes=len(chosen) - number)
        path = inbox / f"{stamp}_{number:02d}_{sample.slug}.eml"
        path.write_bytes(build_eml(sample, sent))
        mtime = time.time() - (len(chosen) - number)
        os.utime(path, (mtime, mtime))
        written.append(path)
    return written
