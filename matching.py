"""Decide which jobs fit my search, what they ask for, and which come first.

Plain rules, no AI.
"""

import re
from dataclasses import dataclass
from datetime import date
from functools import lru_cache

from eligibility import Check, Criteria, Flag, Status
from mentions import find_mentions
from skills import term_pattern
from sources import Board, Job


@dataclass(frozen=True)
class SearchSettings:
    roles: tuple[str, ...]
    internships_only: bool
    locations: tuple[str, ...]
    remote: bool
    min_monthly_pay: float | None
    exclude: tuple[str, ...]
    boards: tuple[Board, ...]


# Does a job fit?

_SOFTWARE = re.compile(
    r"\b(?:software|developer|engineer|engineering|sde|swe|programmer|data\s+scientist)\b",
    re.I,
)
# Each set is one city with its other names.
_CITIES = [
    {"bengaluru", "bangalore"},
    {"gurugram", "gurgaon"},
    {"mumbai", "bombay", "navi mumbai", "thane"},
    {"delhi", "new delhi"},
    {"noida", "greater noida"},
    {"chennai", "madras"},
    {"kolkata", "calcutta"},
    {"kochi", "cochin"},
    {"thiruvananthapuram", "trivandrum"},
    {"mysuru", "mysore"},
    {"vadodara", "baroda"},
    *(
        {name}
        for name in (
            "hyderabad pune ahmedabad jaipur indore chandigarh mohali coimbatore "
            "lucknow nagpur surat bhopal visakhapatnam bhubaneswar dehradun"
        ).split()
    ),
]
_ANYWHERE = re.compile(
    r"\b(?:remote|remotely|global|globally|worldwide|anywhere|work from home|wfh|"
    r"apac|asia|asia pacific|only|first|friendly|fully|100)\b",
    re.I,
)


def cities_in(location: str) -> set[str]:
    """Return the Indian cities a location names, each by one fixed name."""
    return {
        min(names)
        for names in _CITIES
        if any(re.search(rf"\b{name}\b", location, re.I) for name in names)
    }


def _in_place(location: str, wanted: tuple[str, ...]) -> bool:
    here = cities_in(location)
    for place in wanted:
        if place.strip().casefold() == "india":
            if here or re.search(r"\bindia\b", location, re.I):
                return True
        elif cities_in(place) & here or term_pattern(place).search(location):
            return True
    return False


# These sites list jobs in India, and their emails often name only a small town.
_INDIAN_SITES = ("gmail:internshala", "gmail:naukri")


def fits_place(job: Job, settings: SearchSettings) -> bool:
    if job.remote and not settings.remote:
        return False
    if _in_place(job.location, settings.locations):
        return True
    if job.source in _INDIAN_SITES and not cities_in(job.location):
        return any(place.casefold() == "india" for place in settings.locations)
    # A remote job counts only if it does not name another place, such as the USA.
    return job.remote and not re.search(r"[^\W\d_]", _ANYWHERE.sub("", job.location))


def role_match(job: Job, settings: SearchSettings) -> str | None:
    """Return "title", "description", or None if the job is not one of my roles.

    The description counts only for software jobs, because a sales job can also
    describe a company that works on AI.
    """
    patterns = [term_pattern(role) for role in settings.roles]
    if any(pattern.search(job.title) for pattern in patterns):
        return "title"
    if _SOFTWARE.search(job.title):
        if any(pattern.search(job.description) for pattern in patterns):
            return "description"
    return None


def fits(job: Job, settings: SearchSettings) -> bool:
    """Check everything except whether it is an internship."""
    if any(term_pattern(word).search(job.title) for word in settings.exclude):
        return False
    if settings.min_monthly_pay is not None and job.monthly_pay is not None:
        if job.monthly_pay < settings.min_monthly_pay:
            return False
    return fits_place(job, settings) and role_match(job, settings) is not None


# What a job asks for

PARTIAL = "This source gives only part of the description. Read the full job first."

_YEARS = r"(20\d\d(?:\s*(?:,|/|-|–|or|and|&)\s*20\d\d)*)"
_BATCH = [
    re.compile(rf"\b{_YEARS}\s*(?:batch|pass(?:ing)?[\s-]?outs?|graduates?)\b", re.I),
    re.compile(rf"\b(?:batch|class)\s*(?:of)?\s*:?\s*{_YEARS}", re.I),
    re.compile(rf"\bgraduating\s+(?:in|between)\s+(?:\w+\s+)?{_YEARS}", re.I),
]
_OPEN_ENDED = re.compile(r"\s*(?:batch)?\s*(?:or|and)?\s*(?:later|earlier|before|after|onwards?)", re.I)
_CGPA = [
    re.compile(r"\b(\d(?:\.\d+)?)\s*\+?\s*(?:/\s*10\s*)?(?:and above\s+)?CGPA\b", re.I),
    re.compile(
        r"\bCGPA\s*(?:of|:|>=|≥|above|at least|minimum|should be|must be|\s)*\s*"
        r"(\d(?:\.\d+)?)(?![\d%])",
        re.I,
    ),
]
_NUMBER = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)"
_RANGE = r"\s*(?:\+|plus\b)?\s*(?:(?:-|–|to)\s*\d{1,2}\s*\+?\s*)?(?:years?|yrs?)\b"
_EXPERIENCE = [
    # "3+ years of experience", "2-4 yrs experience"
    re.compile(rf"\b{_NUMBER}{_RANGE}['’]?[^.\n]{{0,60}}?\bexperience\b", re.I),
    # "Experience: 3-5 years", "experience of at least 2 years"
    re.compile(
        r"\bexperience\s*(?:required|needed|level)?\s*[:\-–(]?\s*(?:of\s+)?"
        rf"(?:at least\s+|minimum\s+(?:of\s+)?)?{_NUMBER}{_RANGE}",
        re.I,
    ),
    # "5+ years in ML", "at least 2 years working with LLMs"
    re.compile(
        rf"\b{_NUMBER}\s*\+\s*(?:years?|yrs?)\b(?!\s+old)(?:\s+\w+){{0,3}}", re.I
    ),
    re.compile(
        rf"\b(?:at least|more than|minimum(?: of)?)\s+{_NUMBER}\s*(?:years?|yrs?)\b"
        r"(?!\s+old)(?:\s+\w+){0,3}",
        re.I,
    ),
    # "3-6 years in backend engineering". A range is nearly always experience.
    re.compile(
        rf"\b{_NUMBER}\s*(?:-|–|to)\s*\d{{1,2}}\s*\+?\s*(?:years?|yrs?)\b"
        r"(?!\s+(?:old|contract|bond|roadmap|plan|program))(?:\s+\w+){0,3}",
        re.I,
    ),
]
_WORDS = "zero one two three four five six seven eight nine ten".split()
# Years that describe the company, a limit or a wish, not what I need.
_NOT_ASKED_BEFORE = re.compile(
    r"\b(?:we have|we bring|we've|founded|(?:team|company|founders?|leaders|leadership) "
    r"(?:has|have|had|brings?|with)|up to|next|past|last|less than|maximum|max|within|"
    r"preferred|preferably|ideally|nice to have)\b[^.\n]{0,25}$",
    re.I,
)
_OPTIONAL_AFTER = re.compile(
    r"^[^.,;\n]{0,40}\b(?:preferred|nice to have|a plus|a bonus|desirable)\b", re.I
)
# "at least two years of college" is about studying, not working.
_STUDY_AFTER = re.compile(
    r"^(?:(?!\bexperience\b|\band\b)[^.,;\n]){0,50}\b(?:college|university|undergraduate|"
    r"bachelor|b\.?tech|stud(?:y|ies|ying)|degree|coursework|remaining|left|until)\b",
    re.I,
)
TOO_MANY_YEARS = 2  # jobs that ask for this many or more do not suit me


def experience_asked(description: str) -> tuple[int, str]:
    """Return the most years the text asks for, and its words. (0, "") if none.

    The lowest number of a range counts, so "0-2 years" asks for none.
    """
    most = (0, "")
    for pattern in _EXPERIENCE:
        for match in pattern.finditer(description):
            number = match[1].casefold()
            years = _WORDS.index(number) if number in _WORDS else int(number)
            before = description[max(0, match.start() - 60) : match.start()]
            if years > 15 or _NOT_ASKED_BEFORE.search(before):
                continue
            after = description[match.end(1) : match.end() + 60]
            if _OPTIONAL_AFTER.search(description[match.end() :]) or _STUDY_AFTER.search(after):
                continue
            if years > most[0]:
                most = (years, " ".join(match[0].split()))
    return most


def _graduation_years(text: str) -> frozenset[int] | None:
    years: set[int] = set()
    for pattern in _BATCH:
        for match in pattern.finditer(text):
            if _OPEN_ENDED.match(text, match.end()):
                return None  # "2027 or later" is not a list, so leave it to me
            found = [int(year) for year in re.findall(r"20\d\d", match[1])]
            if len(found) == 2 and re.search(r"[-–]", match[1]):
                found = range(found[0], found[1] + 1)
            years.update(found)
    return frozenset(years) or None


@lru_cache(maxsize=2000)  # reading a long description takes a moment
def criteria_of(job: Job) -> Criteria:
    """Read the few requirements that plain code can read safely.

    Everything else that is mentioned becomes a flag, so the result is "unclear"
    and never wrongly "eligible".
    """
    if job.partial:
        # The missing part may change anything, so read nothing from this one.
        return Criteria(flags=(Flag("notice", PARTIAL),))
    text = job.description
    marks = {float(m[1]) for pattern in _CGPA for m in pattern.finditer(text)}
    [cgpa] = marks if len(marks) == 1 and 4 < min(marks) <= 10 else [None]
    years = _graduation_years(text)
    years_needed, words = experience_asked(text)
    experience = (words,) if years_needed else None
    filled = {
        "min_cgpa": cgpa,
        "graduation_years": years,
        "other_requirements": experience,
    }
    flags = [
        Flag(name, message)
        for name, message in find_mentions(text).items()
        if filled.get(name) is None
    ]
    return Criteria(**filled, flags=tuple(flags))


# Jobs that do not suit me

_WHY = {
    "CGPA": "need a higher CGPA",
    "Branch": "are for other branches",
    "Graduation year": "are for another graduation year",
    "Active backlogs": "allow fewer backlogs",
    "Class 10": "need higher class 10 marks",
    "Class 12": "need higher class 12 marks",
}


def not_suitable(job: Job, checks: list[Check]) -> list[tuple[str, str]]:
    """Return why a job does not suit me, as (group, reason). Empty if it may."""
    years, words = experience_asked(job.description)
    reasons = []
    if years >= TOO_MANY_YEARS:
        group = f"ask for {TOO_MANY_YEARS} or more years of experience"
        reasons.append((group, f"Asks for experience: “{words}”"))
    for check in checks:
        if check.status is Status.NOT_ELIGIBLE:
            reasons.append((_WHY.get(check.rule, "have a rule I fail"), check.reason))
    return reasons


# Best match first


_AI_ROLE = re.compile(
    r"\b(?:ai|ml|llms?|gen\s?ai|generative|agentic|machine\s+learning|deep\s+learning)\b", re.I
)


def is_ai_role(job: Job) -> bool:
    """AI, LLM and machine learning roles come before general ones, by title.

    Descriptions do not count, because most software companies now mention AI.
    """
    return bool(_AI_ROLE.search(job.title))


def score(
    job: Job,
    settings: SearchSettings,
    result: tuple[Status, list[Check]] | None,
    matched: list[str],
    missing: list[str],
    today: date,
    times: int = 1,
) -> float:
    """Return a number for sorting only. Higher is better.

    times is how often the company posted this role lately.
    """
    points = 30 if role_match(job, settings) == "title" else 10
    # The 3 stops a job that names a single skill from counting as a perfect match.
    points += 40 * len(matched) / (len(matched) + len(missing) + 3)
    if job.internship:
        points += 25
    if result is not None:
        points += {Status.ELIGIBLE: 20, Status.NOT_ELIGIBLE: -60}.get(result[0], 0)
    points -= 8 * experience_asked(job.description)[0]
    if job.partial:
        points -= 5
    if job.posted is not None:
        points += max(0, 30 - (today - job.posted).days)
    points -= min(30, 10 * (times - 1))
    return points


# Is it the same job from another source?

_COMPANY_ENDINGS = {
    "pvt", "private", "ltd", "limited", "inc", "llc", "llp", "corp", "corporation",
    "technologies", "technology", "software", "solutions", "india", "co", "company",
}  # fmt: skip


def _words(text: str) -> list[str]:
    return re.findall(r"[\w+#]+", text.casefold())


def company_key(company: str) -> str:
    words = _words(company)
    return " ".join([w for w in words if w not in _COMPANY_ENDINGS] or words)


def title_key(title: str) -> str:
    return " ".join(_words(title))


def same_place(one: str, other: str) -> bool:
    """A location that names no city can be the same as any other."""
    here, there = cities_in(one), cities_in(other)
    return not here or not there or bool(here & there)
