"""Remove phone numbers from a notice before it is sent to a model.

Dates, pay and email addresses must survive, so only shapes that phone numbers
really have are matched, not every long run of digits.
"""

import re

REMOVED = "[phone removed]"

_GAP = r"[\s.-]?"
_PHONE = re.compile(
    rf"""
    (?<![\w@.+])                                 # not inside a word or an email
    (?:
        (?:\(?\+?91\)?[\s.-]?|0)?                # India: +91, 91 or 0 may come first
        (?P<mobile>
            [6-9]\d{{9}}
          | \(?[6-9]\d{{4}}\)?[\s.-]\d{{5}}
          | [6-9]\d{{2}}[\s.-]\d{{3}}[\s.-]\d{{4}}
          | [6-9]\d{{3}}[\s.-]\d{{3}}[\s.-]\d{{3}}
          | [6-9]\d{{3}}[\s.-]\d{{6}}
        )
      | 0\d{{2,4}}[\s.-]\d{{6,8}}                # landline with area code
      | 0\d{{2,4}}[\s.-]\d{{3,4}}[\s.-]\d{{4}}
      | 1[89]00{_GAP}\d{{3}}{_GAP}\d{{3,4}}      # toll-free
      | \+\d{{1,3}}(?:[\s.-]?\(?\d{{2,5}}\)?){{2,4}}   # other countries
    )
    (?![\w@])
    """,
    re.VERBOSE,
)
_LABELLED = re.compile(
    r"\b(phone|mobile|mob|call|whatsapp|contact|tel|ph)\b"
    r"(\s*(?:no|number|on|at|us)?[\s.:#-]*)(\+?\d[\d\s().-]{5,}\d)(?![\w@])",
    re.IGNORECASE,
)
_DATE = re.compile(r"\d{1,2}[\s./-]\d{1,2}[\s./-]\d{2,4}|20\d\d[\s./-]\d{1,2}[\s./-]\d{1,2}")


def _replace(match: re.Match) -> str:
    groups = re.findall(r"\d+", match["mobile"] or "")
    if len(groups) > 1 and all(group.endswith("00") for group in groups):
        return match[0]  # a pay range, such as 60000-80000
    return REMOVED


def _replace_labelled(match: re.Match) -> str:
    if _DATE.match(match[3]):
        return match[0]
    return match[1] + match[2] + REMOVED


def remove_phone_numbers(text: str) -> str:
    return _LABELLED.sub(_replace_labelled, _PHONE.sub(_replace, text))
