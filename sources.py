"""Read jobs from public Greenhouse, Lever and Ashby boards, and from Adzuna.

Adzuna is off by default, because it needs a paid plan.

Only official public APIs. Nothing here logs in anywhere or reads a web page.
Docs read on 2026-12-29:
    https://developer.adzuna.com/activedocs
    https://docs.greenhouse.io/job-board.html
    https://github.com/lever/postings-api
    https://developers.ashbyhq.com/docs/public-job-posting-api
"""

import gzip
import html
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from urllib.parse import quote, urlencode, urlsplit

from dotenv import dotenv_values

import providers

TIMEOUT = 40
MAX_BYTES = 40 * 1024 * 1024
MAX_DESCRIPTION = 20_000
ADZUNA_PER_PAGE = 50

INTERNSHIP = re.compile(r"\b(?:intern|interns|internships?|apprentice(?:ship)?)\b", re.I)


class SourceError(Exception):
    """One source could not be read. The message is written for me to read."""


class NotSetUp(SourceError):
    """The source needs a key that I have not added."""


class RateLimited(SourceError):
    """The source asked us to slow down, so ask it nothing more in this search."""


@dataclass(frozen=True)
class Job:
    source: str  # "adzuna", or "greenhouse:groww" for a board
    source_id: str
    company: str
    title: str
    location: str
    description: str
    url: str
    partial: bool = False  # the source gives only part of the description
    remote: bool = False
    internship: bool = False
    pay: str | None = None
    monthly_pay: float | None = None  # the most it pays, only if stated in rupees
    posted: date | None = None
    deadline: date | None = None
    duration: str | None = None


# Reading


def fetch_json(url: str, name: str):
    """Get JSON. Errors never repeat the address, because it can hold a key."""
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "User-Agent": "python-client/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            data = response.read(MAX_BYTES + 1)
            if response.headers.get("Content-Encoding") == "gzip":
                data = gzip.decompress(data)
        if len(data) > MAX_BYTES:
            raise SourceError(f"{name} sent more data than expected.")
        return json.loads(data)
    except urllib.error.HTTPError as error:
        error.close()
        if error.code == 429:
            raise RateLimited(f"{name} asked us to slow down. Try later.") from None
        if error.code in (401, 403):
            raise SourceError(f"{name} refused the request ({error.code}).") from None
        if error.code == 404:
            raise SourceError(f"{name} was not found.") from None
        raise SourceError(f"{name} reported an error ({error.code}).") from None
    except TimeoutError:
        raise SourceError(f"{name} took too long to answer.") from None
    except (OSError, EOFError):
        raise SourceError(f"{name} could not be reached.") from None
    except ValueError:
        raise SourceError(f"{name} sent an answer that could not be read.") from None


class _Text(HTMLParser):
    """Collect the text of a page, with line breaks where blocks end."""

    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("li", "br", "p", "div", "h1", "h2", "h3", "h4", "tr", "ul"):
            self.parts.append("\n- " if tag == "li" else "\n")

    def handle_endtag(self, tag):
        if tag in ("p", "div", "li", "h1", "h2", "h3", "h4"):
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def to_text(markup: str) -> str:
    parser = _Text()
    parser.feed(markup)
    parser.close()
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _day(text) -> date | None:
    try:
        return datetime.fromisoformat(text).date()
    except (TypeError, ValueError):
        return None


def _link(url) -> str:
    """Only web links may be shown, so a bad address cannot run a script."""
    if isinstance(url, str) and urlsplit(url).scheme in ("http", "https"):
        return url
    raise SourceError("A job had no usable link.")


def _rupees(low, high) -> str:
    amounts = [f"{value:,.0f}" for value in dict.fromkeys((low, high)) if value]
    return "Rs " + " - ".join(amounts)


# Company boards

BOARD_NAMES = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby"}
_HOSTS = {
    "boards.greenhouse.io": "greenhouse",
    "job-boards.greenhouse.io": "greenhouse",
    "jobs.lever.co": "lever",
    "jobs.ashbyhq.com": "ashby",
}
_ADDRESSES = {
    "greenhouse": "https://job-boards.greenhouse.io/{}",
    "lever": "https://jobs.lever.co/{}",
    "ashby": "https://jobs.ashbyhq.com/{}",
}
_APIS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}?includeCompensation=true",
}


@dataclass(frozen=True)
class Board:
    company: str
    kind: str  # a key of BOARD_NAMES
    token: str  # the company's name in the board's address

    @property
    def source(self) -> str:
        return f"{self.kind}:{self.token}"

    @property
    def address(self) -> str:
        return _ADDRESSES[self.kind].format(self.token)


def parse_board(company: str, address: str) -> Board:
    """Read a board from its web address, such as https://jobs.lever.co/paytm."""
    parts = urlsplit(address.strip())
    kind = _HOSTS.get((parts.hostname or "").lower())
    token = parts.path.strip("/").split("/")[0]
    if kind is None or not re.fullmatch(r"[\w.%-]+", token):
        raise ValueError(
            f"{company}: use a Greenhouse, Lever or Ashby address, such as "
            "https://jobs.lever.co/paytm."
        )
    return Board(company, kind, token)


def read_board(board: Board) -> list[Job]:
    name = f"{board.company}'s {BOARD_NAMES[board.kind]} board"
    data = fetch_json(_APIS[board.kind].format(quote(board.token, safe="%")), name)
    read = {"greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby}[board.kind]
    try:
        postings = data if board.kind == "lever" else data["jobs"]
        return [read(board, posting) for posting in postings if _is_listed(posting)]
    except (KeyError, TypeError, AttributeError, ValueError):
        raise SourceError(f"{name} sent jobs in a form that changed.") from None


def _is_listed(posting: dict) -> bool:
    return posting.get("isListed") is not False  # only Ashby has this


def _greenhouse(board: Board, posting: dict) -> Job:
    title, location = posting["title"], (posting.get("location") or {}).get("name") or ""
    return Job(
        source=board.source,
        source_id=str(posting["id"]),
        company=board.company,
        title=title.strip(),
        location=location.strip(),
        # Greenhouse escapes the HTML once more, so undo that first.
        description=to_text(html.unescape(posting.get("content") or ""))[:MAX_DESCRIPTION],
        url=_link(posting["absolute_url"]),
        remote="remote" in location.lower(),
        internship=bool(INTERNSHIP.search(title)),
        posted=_day(posting.get("first_published")),
        deadline=_day(posting.get("application_deadline")),
    )


_LEVER_MONTHS = {"per-year-salary": 12, "per-month-salary": 1}


def _lever(board: Board, posting: dict) -> Job:
    categories = posting.get("categories") or {}
    places = categories.get("allLocations") or [categories.get("location") or ""]
    location = "; ".join(places)
    if posting.get("country") == "IN" and "india" not in location.lower():
        location += ", India"
    parts = [posting.get("descriptionPlain") or ""]
    for item in posting.get("lists") or []:
        parts.append(f"{item['text']}\n{to_text(item['content'])}")
    parts.append(posting.get("additionalPlain") or "")
    pay = monthly = None
    salary = posting.get("salaryRange") or {}
    if salary.get("max"):  # some companies leave it at 0
        low, high, unit = salary.get("min"), salary.get("max"), salary.get("interval")
        pay = f"{salary.get('currency')} {low or 0:,} - {high:,} {(unit or '').replace('-', ' ')}"
        if salary.get("currency") == "INR" and unit in _LEVER_MONTHS:
            monthly = high / _LEVER_MONTHS[unit]
    created = posting.get("createdAt")
    return Job(
        source=board.source,
        source_id=posting["id"],
        company=board.company,
        title=posting["text"].strip(),
        location=location,
        description="\n\n".join(p.strip() for p in parts if p.strip())[:MAX_DESCRIPTION],
        url=_link(posting["hostedUrl"]),
        remote=posting.get("workplaceType") == "remote" or "remote" in location.lower(),
        internship=bool(
            INTERNSHIP.search(f"{posting['text']} {categories.get('commitment') or ''}")
        ),
        pay=pay,
        monthly_pay=monthly,
        posted=created
        and datetime.fromtimestamp(created / 1000, timezone.utc).date(),
    )


_ASHBY_MONTHS = {"1 YEAR": 12, "1 MONTH": 1}


def _ashby(board: Board, posting: dict) -> Job:
    places = [posting.get("location") or ""]
    places += [place.get("location") or "" for place in posting.get("secondaryLocations") or []]
    address = (posting.get("address") or {}).get("postalAddress") or {}
    location = "; ".join(place for place in places if place)
    country = address.get("addressCountry") or ""
    if country and country.lower() not in location.lower():
        location += f", {country}"
    compensation = posting.get("compensation") or {}
    monthly = None
    for part in compensation.get("summaryComponents") or []:
        months = _ASHBY_MONTHS.get(part.get("interval"))
        if part.get("currencyCode") == "INR" and months and part.get("maxValue"):
            if part.get("compensationType") == "Salary":
                monthly = part["maxValue"] / months
    return Job(
        source=board.source,
        source_id=posting["id"],
        company=board.company,
        title=posting["title"].strip(),
        location=location,
        description=(posting.get("descriptionPlain") or "").strip()[:MAX_DESCRIPTION],
        url=_link(posting["jobUrl"]),
        # isRemote is also true for hybrid jobs, so it is not used.
        remote=posting.get("workplaceType") == "Remote" or "remote" in location.lower(),
        internship=posting.get("employmentType") == "Intern"
        or bool(INTERNSHIP.search(posting["title"])),
        pay=compensation.get("compensationTierSummary"),
        monthly_pay=monthly,
        posted=_day(posting.get("publishedAt")),
    )


# Adzuna


@dataclass(frozen=True)
class AdzunaKeys:
    app_id: str = field(repr=False)  # never shown when printed
    app_key: str = field(repr=False)


def adzuna_enabled() -> bool:
    """Off by default, because Adzuna needs a paid plan after 25 test requests."""
    values = dotenv_values(providers.ENV_FILE, encoding="utf-8-sig")
    return (values.get("ADZUNA_ENABLED") or "").strip().casefold() == "yes"


def adzuna_keys() -> AdzunaKeys | None:
    values = dotenv_values(providers.ENV_FILE, encoding="utf-8-sig")
    app_id = (values.get("ADZUNA_APP_ID") or "").strip()
    app_key = (values.get("ADZUNA_APP_KEY") or "").strip()
    return AdzunaKeys(app_id, app_key) if app_id and app_key else None


def adzuna_searches(roles: tuple[str, ...], internships_only: bool) -> list[dict]:
    """Ask for all one-word roles together, to use as few requests as possible."""
    single = [role for role in roles if len(role.split()) == 1]
    searches = [{"what_or": " ".join(single)}] if single else []
    searches += [{"what_phrase": role} for role in roles if len(role.split()) > 1]
    if internships_only:
        searches = [search | {"what_and": "internship"} for search in searches]
    return searches


def read_adzuna(search: dict) -> list[Job]:
    """Return the newest page of results for one search in India."""
    keys = adzuna_keys()
    if keys is None:
        raise NotSetUp("Adzuna needs ADZUNA_APP_ID and ADZUNA_APP_KEY in .env.")
    query = urlencode(
        {"app_id": keys.app_id, "app_key": keys.app_key}
        | {"results_per_page": ADZUNA_PER_PAGE, "sort_by": "date", "max_days_old": 45}
        | search
    )
    data = fetch_json(f"https://api.adzuna.com/v1/api/jobs/in/search/1?{query}", "Adzuna")
    try:
        return [_adzuna(posting) for posting in data["results"]]
    except (KeyError, TypeError, AttributeError, ValueError):
        raise SourceError("Adzuna sent jobs in a form that changed.") from None


def _adzuna(posting: dict) -> Job:
    title, description = to_text(posting["title"]), to_text(posting["description"])
    location = (posting.get("location") or {}).get("display_name") or ""
    if "india" not in location.lower():
        location = f"{location}, India".strip(", ")
    low, high = posting.get("salary_min"), posting.get("salary_max")
    pay = monthly = None
    if low or high:
        pay = f"{_rupees(low, high)} a year"
        if str(posting.get("salary_is_predicted")) == "1":
            pay += " (Adzuna's estimate)"
        else:
            monthly = (high or low) / 12
    return Job(
        source="adzuna",
        source_id=str(posting["id"]),
        company=(posting.get("company") or {}).get("display_name") or "Not stated",
        title=title,
        location=location,
        description=description,
        url=_link(posting["redirect_url"]),
        partial=True,  # Adzuna cuts every description at 500 characters
        remote=bool(re.search(r"\bremote\b|work from home", f"{title} {location}", re.I)),
        internship=bool(INTERNSHIP.search(f"{title} {description}")),
        pay=pay,
        monthly_pay=monthly,
        posted=_day(posting.get("created")),
    )
