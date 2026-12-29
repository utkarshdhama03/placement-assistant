"""Check that a text only says things my resume, profile or the notice says.

Plain code. It compares numbers, skills, names and links. It cannot tell whether a
sentence that uses only true words is itself true, so I still read everything.
"""

import re

from skills import find_skills

_WORDS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen twenty"
).split()
_NUMBER = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*(%|percent\b|(?:k|m|x|lakhs?|crores?)\b)?", re.I)
LINK = re.compile(r"(?:https?://|www\.)[^\s|<>]+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.I)
_TOKEN = re.compile(r"[^\W\d_][\w+#&'’.-]*")

# Words that may have a capital without being a name.
_COMMON = set(
    """a about above additionally after all also although am an and any application applications
    applying are as at attached available be because before best both but by can candidate
    could currently dear during each education email engineer engineering excited experience
    final first for from further good greetings happy have having hello here hi hiring how
    i i'd i'm i've if in intern internship is it its job kind last lastly let looking madam
    manager may me more most my name no not now of on once one opportunity or our over phone
    please position ready recently recruiter regarding regards relevant resume role school
    second she sincerely since sir skills so some student subject team thank thanks that the
    their then there these they this those through to today together under until using warm
    we what when where which while who why will with within working would year yes you your
    yours built build created designed developed led made trained tested wrote used added
    deployed implemented improved learned projects project summary beyond alongside across
    please everything having another such being given his her he do does did""".split()
)


def numbers_in(text: str) -> set[str]:
    """Return each number in one fixed form, so 7.30 and 7.3 are the same."""
    text = LINK.sub(" ", text)
    found = set()
    for digits, unit in _NUMBER.findall(text):
        value = float(digits.replace(",", ""))
        unit = {"percent": "%", "lakhs": "lakh", "crores": "crore"}.get(unit.lower(), unit.lower())
        found.add(f"{value:.10g}{unit}")
    # "one" is left out, because it is rarely a count.
    for number, word in enumerate(_WORDS):
        if number != 1 and re.search(rf"\b{word}\b", text, re.I):
            found.add(str(number))
    return found


def _known_words(text: str) -> set[str]:
    words = set()
    for token in _TOKEN.findall(text):
        token = token.casefold().strip(".'’-&")
        words |= {token, *re.split(r"[-.&'’]", token)}
    return words


def names_in(text: str) -> list[str]:
    """Return the words with a capital letter that are not ordinary words."""
    names = []
    for token in _TOKEN.findall(LINK.sub(" ", text)):
        for part in re.split(r"-", re.sub(r"['’]s?$", "", token.strip(".'’-&"))):
            if any(c.isupper() for c in part) and part.casefold() not in _COMMON:
                names.append(part)
    return list(dict.fromkeys(names))


def check_text(text: str, mine: str, notice: str) -> list[str]:
    """Return what the text says that comes from nowhere. Empty if all is known.

    mine is my resume, contact details and profile. notice includes the company and role.
    """
    known = f"{mine}\n{notice}"
    problems = [
        f"The number {number} is not in your resume, profile or the notice."
        for number in sorted(numbers_in(text) - numbers_in(known))
    ]
    my_skills, notice_skills = find_skills(mine), find_skills(notice)
    skills = find_skills(text)
    for skill in skills:
        if skill in my_skills:
            continue
        if skill in notice_skills:
            problems.append(f"{skill} is in the notice but not in your resume. Do not claim it.")
        else:
            problems.append(f"The skill {skill} is not in your resume, profile or the notice.")
    words = _known_words(known)
    for name in names_in(text):
        if name.casefold() not in words and not find_skills(name):
            problems.append(f"The name {name} is not in your resume, profile or the notice.")
    for link in LINK.findall(text):
        if link.rstrip(".,;)").casefold() not in known.casefold():
            problems.append(f"The address {link} is not in your resume or the notice.")
    return problems
