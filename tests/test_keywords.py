import pytest

from fakes import make_message
from mail_router.classifiers.keywords import KeywordClassifier
from mail_router.topics import Topic

classifier = KeywordClassifier()

CASES = [
    # English
    ("Invoice 4471 for October", "Please find attached.", Topic.INVOICE),
    ("Renewal", "Please compare the old policy with the renewal.", Topic.COMPARE_POLICY),
    ("Your new policy", "Attached is your policy document.", Topic.NEW_POLICY),
    ("Quick question", "Am I covered when travelling", Topic.QA),
    # Danish
    ("Faktura nr. 1203", "Betaling inden 14 dage.", Topic.INVOICE),
    ("Fornyelse", "Kan I sammenligne med den gamle police?", Topic.COMPARE_POLICY),
    ("Ny police", "Vedhæftet er jeres vilkår.", Topic.NEW_POLICY),
    ("Spørgsmål om dækning", "Hej", Topic.QA),
    # Dutch
    ("Factuur 2026 0012", "Zie bijlage.", Topic.INVOICE),
    ("Verlenging", "Graag het verschil met de oude polis.", Topic.COMPARE_POLICY),
    ("Uw polis", "In de bijlage vindt u de voorwaarden.", Topic.NEW_POLICY),
    ("Vraag", "Ben ik verzekerd", Topic.QA),
    # German
    ("Rechnung 5521", "Zahlbar in 30 Tagen.", Topic.INVOICE),
    ("Verlängerung", "Bitte Vergleich mit der alten Police.", Topic.COMPARE_POLICY),
    ("Ihre Polizze", "Anbei die Bedingungen.", Topic.NEW_POLICY),
    ("Eine Frage", "Bin ich versichert", Topic.QA),
    # Nothing matches
    ("Lunch on Friday", "See you there.", Topic.OTHER),
]


@pytest.mark.parametrize(("subject", "body", "expected"), CASES)
def test_topics_in_four_languages(subject: str, body: str, expected: Topic) -> None:
    assert classifier.classify(make_message("1", subject, body)) is expected


def test_comparison_wins_over_policy() -> None:
    message = make_message("1", "Policy renewal", "What is the difference between the two policy versions")
    assert classifier.classify(message) is Topic.COMPARE_POLICY


def test_invoice_wins_over_everything() -> None:
    message = make_message("1", "Question about invoice", "Is this policy invoice correct?")
    assert classifier.classify(message) is Topic.INVOICE


def test_word_boundaries() -> None:
    assert classifier.classify_text("the policeman said hi") is Topic.OTHER
    assert classifier.classify_text("call the police") is Topic.NEW_POLICY
    assert classifier.classify_text("policyholder newsletter") is Topic.OTHER


def test_only_start_of_body_is_used() -> None:
    message = make_message("1", "Hello", "x" * 3000 + " invoice")
    assert classifier.classify(message) is Topic.OTHER


def test_custom_rules() -> None:
    custom = KeywordClassifier([(Topic.QA, ["hjælp"])])
    assert custom.classify_text("Jeg har brug for hjælp") is Topic.QA


@pytest.mark.parametrize("subject", ["Renewal: Skov & Co liability, 2025 vs 2026", "Fornyelse", "Verlängerung"])
def test_renewal_is_a_comparison(subject: str) -> None:
    message = make_message("1", subject, "Old and new policy attached.")
    assert classifier.classify(message) is Topic.COMPARE_POLICY
