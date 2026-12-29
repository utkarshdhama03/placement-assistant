"""Find words for a requirement in a notice, without any AI.

A field that nobody filled in only becomes a harmless note. So if the notice does
use words for that requirement, the empty field must be flagged.
"""

import re

# Every message ends like this, so the check can be run again when saving.
EMPTY_FIELD = "but this field is empty."

_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_DAY = r"\d{1,2}(?:st|nd|rd|th)"
# After "10th": a month, another day of the same month, or a place.
_NOT_AFTER = (
    rf"(?!\s*(?:of\s+)?{_MONTH}\b)"
    rf"(?!\s*(?:and|or|to|&|,|/|-|–)\s*{_DAY}\s*(?:of\s+)?{_MONTH}\b)"
    r"(?!\s*(?:floor|main|cross|street|road|avenue|block|anniversary|edition|round)\b)"
)
_NOT_BEFORE = (
    r"(?<!\bby )(?<!\bon )(?<!\bbefore )(?<!\btill )(?<!\buntil )"
    + "".join(
        rf"(?<!\b{month} )"
        for name in (
            "january february march april may june july august september october "
            "november december"
        ).split()
        for month in {name, name[:3]}
    )
)
_MARKS = r"(?:\d\s*%|per\s*cent|marks|board|10th|ssc|matric|class|std)"
_THROUGHOUT = r"%.{0,30}\bthrough\s*out\b|\bthrough\s*out\b.{0,30}%"
# X and XII must be capitals. A lone X also needs a class, a mark or XII beside it.
_ROMAN_10 = (
    r"(?-i:\bX(?=\s*(?:/|&|,|-|and)\s*XII\b)|\bX(?=\s*[:-]?\s*\d+(?:\.\d+)?\s*%)"
    r"|(?<=% in )X\b(?!-))|\bxth\b"
)

_PATTERNS = {
    "min_cgpa": r"\b[cs]\.?\s?g\.?\s?p\.?\s?a\b|\bgpa\b",
    "branches": (
        r"(?<!\bbank )(?<!\bgit )(?<!\bpune )(?<!\bour )(?<!\blocal )(?<!\bmain )"
        r"\bbranch(?:es)?\b(?!\s*(?:office|manager|location|banking|head|,\s*bank))"
        r"|(?<!\bdata )(?<!\bvideo )(?<!\blive )(?<!\bevent )\bstreams?\b"
        r"(?!\s*(?:processing|analytics))"
        r"|\bdisciplines\b|\b(?:any|engineering)\s+discipline\b"
        r"|(?-i:\b(?:CSE|ECE|EEE)\b)"
    ),
    "graduation_years": (
        r"\bbatch(?:es)?\b(?!\s*(?:size|process|job|file|script|timing))"
        r"(?!\s+of\s+\d{1,3}\b)"
        r"(?!\s*(?:and|or|vs\.?|versus|/|&)\s*(?:real|near|stream|online))"
        r"|\bpass(?:ed|ing)?[\s-]?outs?\b|\byear\s+of\s+(?:passing|graduation)\b"
        r"|\b20\d\d\s+graduates\b|\bgraduating\b"
    ),
    "max_active_backlogs": (
        r"(?<!\bsprint )(?<!\bproduct )\bback[\s-]?logs?\b(?!\s*(?:grooming|refinement))"
        r"|\barrears?\b"
    ),
    "min_class_10": (
        rf"{_NOT_BEFORE}\b10th\b{_NOT_AFTER}|\b(?:class|std|standard|grade)\s*(?:10|x)\b"
        rf"|\btenth\b{_NOT_AFTER}|\bsslc\b|\bssc\b|\bmatric\w*|{_ROMAN_10}"
        r"|%[^.]{0,20}\b10\s*(?:/|&|and|,)\s*12\b(?![/-]\d)"
        rf"|{_THROUGHOUT}"
    ),
    "min_class_12": (
        rf"{_NOT_BEFORE}\b12th\b{_NOT_AFTER}|\b(?:class|std|standard|grade)\s*12\b"
        rf"|\btwelfth\b{_NOT_AFTER}|\b10\s*\+\s*2\b|\bhsc\b|(?-i:\bXII\b)|\bxiith\b"
        r"|\b(?:higher|senior)\s+secondary\b"
        rf"|{_MARKS}.{{0,40}}\bintermediate\b(?!\s*(?:level|knowledge|skill))"
        rf"|\bintermediate\b.{{0,20}}{_MARKS}"
        r"|%[^.]{0,20}\b10\s*(?:/|&|and|,)\s*12\b(?![/-]\d)"
        rf"|{_THROUGHOUT}"
    ),
    "other_requirements": (
        r"\bgap\s+(?:years?|in\s+(?:education|studies))\b"
        r"|\b(?:year|academic|education|educational)\s+gaps?\b"
        r"|\b(?:service|employment)\s+(?:bond|agreement)\b|\bsign\s+a\s+bond\b"
    ),
}
_COMPILED = {name: re.compile(p, re.IGNORECASE) for name, p in _PATTERNS.items()}


def find_mentions(text: str) -> dict[str, str]:
    """Return a message for each requirement field whose words are in the text."""
    text = " ".join(text.split())  # a phrase may be split over two lines
    messages = {}
    for name, pattern in _COMPILED.items():
        match = pattern.search(text)
        if match:
            start = text.rfind(" ", 0, max(0, match.start() - 20)) + 1
            end = text.find(" ", match.end() + 20)
            words = text[start : end if end != -1 else None]
            messages[name] = f"The notice says “{words}”, {EMPTY_FIELD}"
    return messages
