"""Find the jobs in alert emails from LinkedIn, Internshala and Naukri. No AI.

Email text is only ever compared and copied. Nothing in it is followed, and no link
is opened. A job is kept only if two parts of the email agree on it, such as the
words shown and the address of the link. Otherwise the email is reported.

The LinkedIn and Internshala layouts were checked against real alerts in December
2026. The Naukri one was not, because none had arrived. See DESIGN.md.
"""

import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from html.parser import HTMLParser
from urllib.parse import unquote

import gmail
from sources import INTERNSHIP, Job, SourceError

DAYS = 14  # how long a job from an alert stays on the Found page


@dataclass(frozen=True)
class Site:
    key: str
    name: str
    senders: tuple[str, ...]  # full addresses, or a domain


# LinkedIn and Internshala send messages and adverts from other addresses. Those are
# never read. No real Naukri alert has been seen, so its address is not known yet.
SITES = (
    Site("linkedin", "LinkedIn", ("jobalerts-noreply@linkedin.com", "jobs-listings@linkedin.com")),
    Site("internshala", "Internshala", ("student@internshala.com",)),
    Site("naukri", "Naukri", ("naukri.com",)),
)


class _Reader(HTMLParser):
    """Collect every piece of text, and the text inside each link."""

    def __init__(self):
        super().__init__()
        self.lines: list[str] = []
        self.links: list[tuple[str, list[str]]] = []
        self._hidden = 0
        self._open = False

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "title"):
            self._hidden += 1
        if tag == "a":
            self.links.append((dict(attrs).get("href") or "", []))
            self._open = True

    def handle_endtag(self, tag):
        if tag in ("style", "script", "title"):
            self._hidden = max(0, self._hidden - 1)
        if tag == "a":
            self._open = False

    def handle_data(self, data):
        text = " ".join(data.split())
        if text and not self._hidden:
            self.lines.append(text)
            if self._open:
                self.links[-1][1].append(text)


def _read_html(markup: str) -> _Reader:
    reader = _Reader()
    reader.feed(markup)
    reader.close()
    return reader


def _slug(text: str) -> str:
    """Write text the way these sites write it in an address."""
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")


def _letters(text: str) -> str:
    """Keep only letters and digits. Addresses drop signs such as . & and ( )."""
    return re.sub(r"[^a-z0-9]", "", text.casefold())


def _starts(slug: str, lines: list[str]) -> tuple[str, str] | None:
    """Return the longest line the address starts with, and the rest of the address."""
    words = slug.split("-")
    for count in range(len(words), 0, -1):
        start = "".join(words[:count])
        for line in lines:
            if start and _letters(line) == start:
                return line, "-".join(words[count:])
    return None


# What a job card says besides title, company and place

_PAY = re.compile(r"(?:(?:₹|Rs\b|INR\b|\$|€|£).*\d.*|unpaid|performance based)", re.I)
_DURATION = re.compile(r"\d+(?:\s*-\s*\d+)?\s+(?:days?|weeks?|months?)", re.I)
_AGO = re.compile(r"(\d+)\s+(day|week|month)s?\s+ago", re.I)


def _first(pattern: re.Pattern, lines: list[str]) -> str | None:
    """Return the first line that is only this, so an advert's sentence never counts."""
    return next((line for line in lines if pattern.fullmatch(line)), None)


def _monthly(pay: str | None) -> float | None:
    """Return the most it pays a month in rupees, or None if that is not clear."""
    if pay is None:
        return None
    if pay.casefold() == "unpaid":
        return 0
    match = re.fullmatch(r"(?:₹|Rs\.?|INR)\s*([\d,]+)(?:\s*-\s*([\d,]+))?\s*/\s*(month|year)", pay)
    if match is None:
        return None
    most = float((match[2] or match[1]).replace(",", ""))
    return most / 12 if match[3] == "year" else most


def _posted(lines: list[str], received: date) -> date:
    """Use the age on the card, such as "2 weeks ago". Without one, the email's date."""
    age = _first(_AGO, lines)
    if age is None:
        return received
    number, unit = _AGO.fullmatch(age).groups()
    return received - timedelta(int(number) * {"day": 1, "week": 7, "month": 30}[unit.lower()])


# One function for each site. Each returns (jobs, job links it could not read).

_LINKEDIN = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[\w%-]*-)?(\d+)")


def _linkedin(email: gmail.Email) -> tuple[list[Job], int]:
    """The plain text has title, company and place on three lines before each link.

    The title must also be the text of the same job's link in the HTML part, and the
    company and place must be in that part too. Finding the title this way also skips
    the greeting, which comes straight before the first job.
    """
    reader = _read_html(email.html)
    shown = " ".join(reader.lines).casefold()
    titles: dict[str, set[str]] = {}
    for address, words in reader.links:
        if match := _LINKEDIN.search(unquote(address)):
            texts = {*words, " ".join(words)}
            titles.setdefault(match[1], set()).update(t.casefold() for t in texts)
    jobs, unread, seen, block = [], 0, set(), []
    for line in email.text.splitlines():
        line = " ".join(line.split())
        match = _LINKEDIN.search(unquote(line))
        if match is None:
            if re.fullmatch(r"[-=_]{5,}", line):
                block = []
            elif line:  # a blank line can come inside a job
                block.append(line)
            continue
        lines, block = block, []
        if match[1] in seen:
            continue
        seen.add(match[1])
        starts = [n for n, x in enumerate(lines) if x.casefold() in titles.get(match[1], ())]
        card = lines[starts[-1] :] if starts else []
        if len(card) < 3 or any(x.casefold() not in shown for x in card[1:3]):
            unread += 1
            continue
        title, company, place = card[:3]
        # Only the HTML part says "On-site", "Hybrid" or "Remote".
        kind = re.search(
            re.escape(f"{company} · {place}".casefold()) + r" \((on-site|hybrid|remote)\)", shown
        )
        if kind:
            place += f" ({kind[1].capitalize()})"
        jobs.append(
            _job("linkedin", match[1], title, company, place, card[3:],
                 f"https://www.linkedin.com/jobs/view/{match[1]}/", email)
        )  # fmt: skip
    return jobs, unread + len(titles.keys() - seen)


_INTERNSHALA = re.compile(
    r"internshala\.com/(internship|job)/detail/(([a-z0-9-]+?)-at-([a-z0-9-]*?[a-z-])(\d{6,}))"
)


def _internshala(email: gmail.Email) -> tuple[list[Job], int]:
    """One link covers the whole card: title, company, place, duration, pay and age.

    The address holds the title and company too, and both must agree.
    """
    reader = _read_html(email.html)
    jobs, unread = [], 0
    for match, card in _links(reader, _INTERNSHALA):
        kind, path, start, company_slug, number = match.groups()
        home = bool(re.match(r"(?:work-from-home|remote)-", start))
        start = re.sub(r"^(?:work-from-home-|remote-|part-time-)+", "", start)
        title = _starts(start, card)
        rest = title and re.fullmatch(r"(?:internship|job|fresher-job)?-?(?:in-(.+))?", title[1])
        after = card[card.index(title[0]) + 1 :] if rest else []
        if not after or _letters(after[0]) != _letters(company_slug):
            unread += 1
            continue
        company, *others = after
        place = "Work from home" if home else (rest[1] or "").replace("-", " ").title()
        if others and not home and _letters(others[0]).startswith(_letters(place)):
            place = others[0]  # as the card writes it, such as "Gurgaon (Hybrid)"
        jobs.append(
            _job("internshala", number, title[0], company, place, others,
                 f"https://internshala.com/{kind}/detail/{path}", email,
                 internship=kind == "internship", remote=home)
        )  # fmt: skip
    return jobs, unread


_NAUKRI = re.compile(r"naukri\.com/(job-listings-([a-z0-9-]+?)-(\d{6,}))")


def _naukri(email: gmail.Email) -> tuple[list[Job], int]:
    """The address holds title, company, place and years. The email must agree."""
    reader = _read_html(email.html)
    jobs, unread = [], 0
    for match, words in _links(reader, _NAUKRI):
        path, slug, number = match.groups()
        title = _starts(slug, reader.lines)
        company = _starts(title[1], reader.lines) if title else None
        rest = re.fullmatch(r"(.*?)-?(\d+)-to-(\d+)-years", company[1]) if company else None
        if rest is None:
            unread += 1
            continue
        places = [x for x in reader.lines if rest[1] and _slug(x) == rest[1]]
        place = places[0] if places else rest[1].replace("-", " ").title()
        text = [f"Experience: {rest[2]}-{rest[3]} years", *words]
        jobs.append(
            _job("naukri", number, title[0], company[0], place, text,
                 f"https://www.naukri.com/{path}", email)
        )  # fmt: skip
    return jobs, unread


def _links(reader: _Reader, pattern: re.Pattern):
    """Return each job's address match once, with all the text of its links."""
    found: dict[str, tuple[re.Match, list[str]]] = {}
    for address, words in reader.links:
        # A tracking link can carry the real address inside it. It is not opened.
        if match := pattern.search(unquote(unquote(address))):
            found.setdefault(match[match.lastindex], (match, []))[1].extend(words)
    return list(found.values())


def _job(key, number, title, company, place, lines, url, email, internship=None, remote=False):
    """lines is the rest of the card."""
    pay = _first(_PAY, lines)
    return Job(
        source=f"gmail:{key}",
        source_id=number,
        company=company,
        title=title,
        location=place,
        description="\n".join(lines),
        url=url,  # without the tracking part, which can hold a private sign-in code
        partial=True,
        remote=remote or bool(re.search(r"\bremote\b|work from home", place, re.I)),
        internship=bool(INTERNSHIP.search(title)) if internship is None else internship,
        posted=_posted(lines, email.received),
        pay=pay,
        monthly_pay=_monthly(pay),
        duration=_first(_DURATION, lines),
    )


_READERS = {"linkedin": _linkedin, "internshala": _internshala, "naukri": _naukri}


def read_alerts(site: Site) -> tuple[list[Job], str]:
    """Return the jobs in one site's recent alerts, and anything I should know."""
    emails = gmail.read_emails(site.senders, DAYS)
    if not emails:
        return [], f"No emails from {site.name} job alerts in the last {DAYS} days."
    jobs: dict[str, Job] = {}
    counts = Counter()
    for email in emails:
        found, unread = _READERS[site.key](email)
        for job in found:
            jobs.setdefault(job.source_id, job)  # the newest email comes first
        counts["jobs not read"] += unread
        counts["emails without jobs"] += not found and not unread
    notes = []
    if counts["jobs not read"]:
        notes.append(f"{counts['jobs not read']} jobs were in a format the app does not know")
    if counts["emails without jobs"]:
        notes.append(f"{counts['emails without jobs']} emails had no job links it knows")
    note = f"{site.name}: {' and '.join(notes)}, so they were left out." if notes else ""
    if not jobs:
        # Raising keeps the jobs from the last good search.
        raise SourceError(f"{note} Nothing was guessed.")
    return list(jobs.values()), note
