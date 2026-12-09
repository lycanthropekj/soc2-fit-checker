"""Fixture tests for the parts of soc2_check that decide a verdict. Run: python -m pytest -q  (or python test_soc2_check.py)"""
import re
from soc2_check import TYPE2, TYPE1, PENDING, sentence_score, excerpt

TYPE2_YES = ["We have completed our SOC 2 Type II audit.", "SOC 2® Type 2 report available", "SOC2 Type-II",
             "an independent Type II SOC 2 examination", "SOC 2 Type 2 Compliant", "SOC2 Type2 annual attestation"]
TYPE2_NO = ["SOC 2 Type I report", "SOC 2 compliant", "SOC 1 Type II", "ISO 27001", "Type II diabetes care"]
PENDING_YES = ["We are working towards SOC 2 Type II", "Our SOC 2 Type II audit is currently underway",
               "We expect to receive our SOC 2 Type II report in Q3"]
PENDING_NO = ["We have completed our SOC 2 Type II audit, conducted by an independent firm."]


def test_type2_matches():
    for s in TYPE2_YES:
        assert TYPE2.search(s), s


def test_type2_rejects():
    for s in TYPE2_NO:
        assert not TYPE2.search(s), s


def test_type1_detected():
    assert TYPE1.search("SOC 2 Type I report") and not TYPE1.search("SOC 2 Type II report")


def test_pending_language():
    for s in PENDING_YES:
        assert PENDING.search(s), s
    for s in PENDING_NO:
        assert not PENDING.search(s), s


def test_statement_beats_menu():
    menu = "Home Products Pricing Security SOC 2 Type II Careers Blog Contact Us Request A Demo Login"
    claim = "We completed our SOC 2 Type II audit. The report is available under NDA."
    assert sentence_score(claim) > sentence_score(menu)


def test_excerpt_contains_match():
    text = "Intro text. Our platform is secure. We maintain a SOC 2 Type II report. Ask us for a copy."
    m = TYPE2.search(text)
    assert "SOC 2 Type II" in excerpt(text, m)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
