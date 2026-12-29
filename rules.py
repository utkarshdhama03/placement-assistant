"""Rules that decide whether an application may be sent without asking me.

Each rule returns a reason to stop, or None. Anything a rule cannot confirm is a
reason to stop. No AI: notice text is only searched, so it cannot give orders.
"""

import re
from dataclasses import dataclass
from datetime import date

from eligibility import Criteria, Status
from extraction import _written_date
from matching import _ANYWHERE, _CITIES, SearchSettings, _in_place, cities_in
from skills import term_pattern
from sources import INTERNSHIP, Job

DAILY_LIMIT = 5

EMAIL = re.compile(r"(?<![\w.+-])[\w+-]+(?:\.[\w+-]+)*@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}(?![\w-])")
_APPLY = re.compile(
    r"\b(?:apply|send|mail|e-?mail|share|submit|forward|drop)\b(?=.*\b(?:resume|cv|application|apply)s?\b)"
    r"|\b(?:resumes?|cvs?|applications?)\b(?=.*\b(?:to|at|on)\b)|\bapply\b",
    re.I | re.S,
)
_NOT_APPLY = re.compile(
    r"\b(?:quer(?:y|ies)|questions?|doubts?|support|contact|complain\w*|report|not|never|don'?t|"
    r"scam|fraud\w*|fake|privacy|grievance|unsubscribe|accommodations?|help)\b|n['’]t\b",
    re.I,
)


@dataclass(frozen=True)
class Candidate:
    """One saved or found job, ready to be judged."""

    company: str
    role: str
    text: str
    status: Status | None  # None if I have no profile
    criteria: Criteria
    deadline: date | None
    pay: str | None
    job: Job | None = None  # the found job it came from
    partial: bool = False


# The address to apply to


def _sentences(text: str) -> list[str]:
    """Split into sentences. An address alone on a line belongs to the line before."""
    parts: list[str] = []
    for line in text.splitlines():
        for part in re.split(r"(?<=[.!?;])\s+", line.strip()):
            if not part:
                continue
            if parts and (EMAIL.fullmatch(part.strip(" .:")) or parts[-1].endswith(":")):
                parts[-1] += " " + part
            else:
                parts.append(part)
    return parts


def _apply_sentences(text: str) -> list[tuple[str, str]]:
    """Return (address, sentence) where a sentence tells me to apply to that address."""
    found = []
    for sentence in _sentences(text):
        addresses = EMAIL.findall(sentence)
        without = EMAIL.sub(" ", sentence)
        if addresses and _APPLY.search(without) and not _NOT_APPLY.search(without):
            found += [(address, sentence) for address in addresses]
    return found


def application_address(text: str) -> str | None:
    """Return the one address the notice says to apply to, or None if not clear."""
    addresses = {address.casefold() for address, _ in _apply_sentences(text)}
    return addresses.pop() if len(addresses) == 1 else None


# Things I must not send or cannot answer

_ASKS = [
    ("asks for money", (
        r"\bfees?\b|\bdeposits?\b|\b(?:registration|processing|application|training|security|"
        r"joining|refundable|nominal|one[\s-]time)\s+(?:charges?|amount|cost|payment)\b|"
        r"\bupi\b|\bgpay\b|\bphonepe\b|\bpaytm\b|\bpaypal\b|\brefundable\b|\bpayable\b|"
        r"\bcharge(?:s|d|able)\b|\bcharge\s+of\s+(?:rs|inr|₹|\d)|\b(?:buy|purchase)\b|"
        r"\bsend\s+(?:us\s+)?(?:rs\b|inr\b|₹|\d)|\bto\s+be\s+paid\s+by\b|"
        r"\b(?:pay|transfer|remit)\s+(?:us\s+)?(?:an?\s+|the\s+)?(?:rs\b|inr\b|₹|\d|amount|sum|small)"
    )),
    ("asks for an ID document or bank details", (
        r"\baa?dh?aa?r\b|\bpan\s*(?:card|number|no\b)|(?-i:\bPAN\b)|\bpassports?\b|\bvoter\b|"
        r"\bdriving\s+licen[cs]e\b|\b(?:id|identity|address)\s*(?:card|proof|document)s?\b|"
        r"\b(?:government|govt|college|student|photo|valid)[\s-]*(?:issued\s+)?id\b|\bbank\s+(?:account|details|statement)|\bdate of birth\b|\bdob\b"
    )),
    ("asks for something your profile cannot answer", (
        r"\bcover\s+letter\b|\bportfolio\b|\bstatement of purpose\b|\bsop\b|\bvideo\b|"
        r"\bassignment\b|\btake[\s-]home\b|\breferences\b|\bnotice\s+period\b|"
        r"\b(?:expected|current|last)\s+(?:stipend|salary|ctc|pay)\b|\bavailability\b|"
        r"\bavailable\s+(?:for|from|to|full)\b|\bimmediate(?:ly)?\s+(?:join\w*|start\w*|available)\b|"
        r"\b(?:able|willing|ready)\s+to\b|\brelocat\w*\b|\bown\s+laptop\b|\bphoto(?:graph)?s?\b|"
        r"\bsubject\s*(?:line|:|as|should|must)|\b(?:mention|specify|answer|state|tell\s+us)\b|"
        r"\bessay\b|\bpoem\b|\bshort\s+(?:note|write[\s-]?up|paragraph|introduction|answer)\b|"
        r"\bwrite\s+(?:to\s+)?(?:us|a|an|about|down|your)\b|"
        r"\b(?:explain|describe)\s+(?:your|how|why|a|an|any|one)\b|"
        r"\b(?:include|share|send|provide|give|add|enter|carry|bring|attach)\s+(?:us\s+)?(?:your|a|an)\s+"
        r"(?!(?:updated\s+|latest\s+)?(?:resume|cv|application)\b)|"
        r"\bquestionnaire\b|\bquestions\b|\bwhy\s+(?:you|do|should|are)\b|"
        r"\bfill\b|\bgoogle\s+form\b|\bforms\.gle\b|\bdocs\.google\.com/forms\b|\btypeform\b|"
        r"\b(?:attach|send|share|submit|upload|bring|provide|include)\b[^.\n]{0,60}"
        r"\b(?:certificates?|mark\s*sheets?|transcripts?|github|linkedin|links?|work\s+samples?|"
        r"letters?|copy|copies|documents?)\b"
    )),
]  # fmt: skip
_FRIENDLY = re.compile(r"^\W*(?:are you\s+)?(?:interested|excited|ready|sounds good|curious)\b[^?]{0,40}\?", re.I)

# The only words a plain "send your resume to" sentence may use.
_PLAIN = set(
    """a all an and applicants application applications apply applying are as at be before by
    candidate candidates cv cvs date deadline directly drop e eligible email emails for format
    forward from hr how id in interested internship is job kindly last later latest mail may no
    now of on opening or our pdf please position post resume resumes role send share should
    students submit than that the their this through to updated us via who will with you your
    can must shortlisted am pm ist jan january feb february mar march apr april june jun july
    jul aug august sep sept september oct october nov november dec december st nd rd th""".split()
)


def asks_for(text: str) -> list[str]:
    """Return what the notice asks for that I must not, or cannot, send by myself."""
    reasons = []
    for reason, pattern in _ASKS:
        if match := re.search(pattern, text, re.I):
            start, end = max(0, match.start() - 25), match.end() + 25
            words = " ".join(text[start:end].split())
            reasons.append(f"The notice {reason}: “…{words}…”")
    for sentence in _sentences(text):
        if "?" in sentence and not _FRIENDLY.search(sentence):
            reasons.append(f"The notice asks a question: “{sentence[:100]}”")
            break
    return reasons


_DEADLINE = re.compile(
    r"\bdeadline\b|\blast\s+(?:date|day)\b|\bclos(?:e|es|ing)\s+(?:on|by|date|in|soon|today|tomorrow)\b|"
    r"\bapply\s+(?:by|before|within)\b|\bon\s+or\s+before\b|\bno\s+later\s+than\b|"
    r"\b(?:open|valid)\s+(?:till|until)\b|\bexpir\w+\b",
    re.I,
)
_CLOSED = re.compile(
    r"\b(?:applications?|positions?|roles?|openings?|vacanc\w+|hiring|registrations?|internships?)\b"
    r"[^.\n]{0,30}\b(?:closed|filled|paused|cancelled|withdrawn|on\s+hold|over|ended)\b",
    re.I,
)


def _deadline_problem(text: str, deadline: date | None) -> str | None:
    """Compare the saved deadline with every date the notice gives for applying."""
    if match := _CLOSED.search(text):
        return f"The notice may be closed: “{match[0]}”"
    applying = {sentence for _, sentence in _apply_sentences(text)}
    for sentence in _sentences(text):
        asked = _DEADLINE.search(sentence)
        if not asked and sentence not in applying:
            continue
        written = _written_date(sentence.casefold())
        if deadline is None and (asked or written):
            return "The notice mentions a deadline, but none is saved."
        if written and deadline:
            year, month, day, _ = written
            if (month, day) != (deadline.month, deadline.day) or year not in (None, deadline.year):
                return "The notice gives a date that differs from the saved deadline."
    return None


def _unusual_instructions(candidate: Candidate) -> str | None:
    names = set(re.findall(r"[a-z]+", f"{candidate.company} {candidate.role}".casefold()))
    for _, sentence in _apply_sentences(candidate.text):
        words = re.findall(r"[a-z]+", EMAIL.sub(" ", sentence).casefold())
        strange = [word for word in words if word not in _PLAIN and word not in names]
        if strange:
            shown = ", ".join(dict.fromkeys(strange[:4]))
            return f"The instructions for applying say more than “send your resume”: {shown}"
    return None


# Pay and place


def monthly_pay(pay: str) -> float | None:
    """Return the least it pays a month in rupees, or None if that is not clear."""
    text = pay.casefold().replace(",", "")
    if not re.search(r"₹|\brs\b|\binr\b|rupees", text) or re.search(r"[$€£]|up\s*to|performance", text):
        return None
    numbers = [
        float(n) * (1000 if k else 1)
        for n, k in re.findall(r"(\d+(?:\.\d+)?)\s*(k\b)?", text)
    ]
    if not numbers or re.search(r"\bl\b|lakh|lac|lpa|crore", text):
        return None
    least = min(numbers)
    if re.search(r"month|\bpm\b|p\.m", text):
        return least
    return least / 12 if re.search(r"year|annum|\bpa\b|p\.a", text) else None


_NOT_REMOTE = re.compile(
    r"\b(?:no|not|non|never|isn['’]?t|cannot|can['’]?t|without)\b[\s-]*(?:\w+\s+){0,4}(?:remote|wfh|work from home)"
    r"|\b(?:remote\w*|wfh|work from home)\b[^.\n]{0,40}\b(?:not|no|never|unavailable|isn['’]?t|cannot|can['’]?t)\b",
    re.I,
)
_ABROAD = re.compile(
    r"\b(?:united states|america|canada|mexico|brazil|united kingdom|england|london|ireland|dublin|"
    r"germany|berlin|munich|france|paris|spain|madrid|barcelona|portugal|lisbon|italy|netherlands|"
    r"amsterdam|belgium|switzerland|zurich|austria|vienna|poland|warsaw|sweden|stockholm|norway|"
    r"denmark|copenhagen|finland|helsinki|romania|ukraine|turkey|israel|egypt|nigeria|kenya|"
    r"south africa|dubai|abu dhabi|uae|emirates|qatar|doha|saudi arabia|riyadh|singapore|malaysia|"
    r"indonesia|jakarta|philippines|manila|vietnam|thailand|bangkok|china|beijing|shanghai|"
    r"hong kong|taiwan|japan|tokyo|korea|seoul|australia|sydney|melbourne|new zealand|new york|"
    r"san francisco|seattle|boston|texas|california|toronto|vancouver|nepal|sri lanka|bangladesh|"
    r"pakistan|europe)\b|\b(?-i:USA|UK|EU|US(?=[\s-](?:only|based|citizen|resident|time)))\b|\bU\.S\.",
    re.I,
)
# Words a location may have besides my cities. Any other word could be another place.
_PLACE_WORDS = re.compile(
    r"\b(?:india|pan|in|or|and|office|on[\s-]?site|hybrid|full|part|time|city|ncr|across|"
    r"andhra pradesh|gujarat|haryana|karnataka|kerala|madhya pradesh|maharashtra|odisha|punjab|"
    r"rajasthan|tamil nadu|telangana|uttar pradesh|uttarakhand|west bengal)\b",
    re.I,
)


def _place_problem(candidate: Candidate, settings: SearchSettings) -> str | None:
    unsure = "The place could not be confirmed as one of yours."
    if _ABROAD.search(candidate.text):
        return f"{unsure} The notice names a place abroad."
    line = re.search(r"\blocation\s*[:\-–]\s*(.+)", candidate.text, re.I)
    if candidate.job is not None:
        location, remote = candidate.job.location, candidate.job.remote
    else:
        location = line[1] if line else candidate.text
        remote = bool(re.search(r"\bremote\b|\bwork from home\b|\bwfh\b", location, re.I))
    if remote and (not settings.remote or _NOT_REMOTE.search(candidate.text)):
        return unsure
    cities = cities_in(location)
    if not all(_in_place(city, settings.locations) for city in cities):
        return unsure
    if candidate.job is not None or line:
        rest = _PLACE_WORDS.sub(" ", _ANYWHERE.sub(" ", location))
        for name in (*settings.locations, *(n for names in _CITIES for n in names)):
            rest = term_pattern(name).sub(" ", rest)
        if re.search(r"[^\W\d_]", rest):
            return unsure
    return None if remote or cities or _in_place(location, settings.locations) else unsure


# All of them together


def reasons_to_stop(
    candidate: Candidate, settings: SearchSettings, today: date, applied: bool, sent_today: int
) -> list[str]:
    """Return every reason not to send. Only an empty list allows sending."""
    c, reasons = candidate, []
    if c.status is None:
        reasons.append("There is no profile to check against.")
    elif c.status is not Status.ELIGIBLE:
        reasons.append(f"The eligibility result is {c.status.value}, not eligible.")
    if c.partial:
        reasons.append("Only part of the description is known.")
    if c.criteria.flags:
        reasons.append(f"{len(c.criteria.flags)} flags are not resolved.")
    if c.deadline is not None and c.deadline < today:
        reasons.append(f"The deadline was {c.deadline}.")
    elif c.deadline == today:
        reasons.append("The deadline is today, and the hour may have passed.")
    if date_problem := _deadline_problem(c.text, c.deadline):
        reasons.append(date_problem)
    if not any(term_pattern(role).search(c.role) for role in settings.roles):
        reasons.append("The role is not one of yours.")
    if any(term_pattern(word).search(c.role) for word in settings.exclude):
        reasons.append("The role has a word you exclude.")
    is_internship = c.job.internship if c.job else INTERNSHIP.search(f"{c.role}\n{c.text}")
    if settings.internships_only and not is_internship:
        reasons.append("It is not clearly an internship.")
    if place := _place_problem(c, settings):
        reasons.append(place)
    if settings.min_monthly_pay:
        pay = monthly_pay(c.pay or "")
        if pay is None:
            reasons.append("The pay could not be compared with your minimum.")
        elif pay < settings.min_monthly_pay:
            reasons.append("The pay is below your minimum.")
    if application_address(c.text) is None:
        reasons.append("The notice does not name one clear address to apply to.")
    elif strange := _unusual_instructions(c):
        reasons.append(strange)
    reasons += asks_for(c.text)
    for name in (c.company, c.role):
        # These two go into the email, so they must look like names.
        if len(name) > 80 or re.search(r"[\n\r@<>]|https?:|www\.", name):
            reasons.append("The company or role does not look like a name.")
            break
    if applied:
        reasons.append("You have already applied for this.")
    if sent_today >= DAILY_LIMIT:
        reasons.append(f"The daily limit of {DAILY_LIMIT} is reached.")
    return reasons
