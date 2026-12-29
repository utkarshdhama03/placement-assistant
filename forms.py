"""Turn the text typed into a form into checked Python values.

Each parse function returns (result, errors). errors maps a field name to a
message, and the result is None if there are any errors.
"""

from dataclasses import dataclass
from datetime import date

from eligibility import Branches, Criteria, Profile
from matching import SearchSettings
from resume import Resume, split_skills
from sources import Board, parse_board


@dataclass(frozen=True)
class Notice:
    original_text: str
    criteria: Criteria
    deadline: date | None
    pay: str | None
    skills: tuple[str, ...] | None


def parse_profile(values: dict[str, str]) -> tuple[Profile | None, dict[str, str]]:
    errors = {}
    profile = Profile(
        cgpa=_read(values, errors, "cgpa", _cgpa, required=True),
        branches=_read(values, errors, "branches", _names, required=True),
        graduation_year=_read(values, errors, "graduation_year", _year, required=True),
        active_backlogs=_read(
            values, errors, "active_backlogs", _backlogs, required=True
        ),
        class_10=_read(values, errors, "class_10", _percentage),
        class_12=_read(values, errors, "class_12", _percentage),
    )
    return (None if errors else profile), errors


def parse_names(
    values: dict[str, str],
) -> tuple[tuple[str, str] | None, dict[str, str]]:
    """Read the company and role."""
    errors = {}
    company = _read(values, errors, "company", str, required=True)
    role = _read(values, errors, "role", str, required=True)
    return (None if errors else (company, role)), errors


def parse_notice(values: dict[str, str]) -> tuple[Notice | None, dict[str, str]]:
    errors = {}
    _read(values, errors, "original_text", str, required=True)
    # Keep the original text as pasted. Browsers send line ends as \r\n.
    text = values["original_text"].replace("\r\n", "\n")
    branches = _read(values, errors, "branches", _branches)
    years = _read(values, errors, "graduation_years", _years)
    criteria = Criteria(
        min_cgpa=_read(values, errors, "min_cgpa", _cgpa),
        branches=branches,
        graduation_years=None if years is None else frozenset(years),
        max_active_backlogs=_read(values, errors, "max_active_backlogs", _backlogs),
        min_class_10=_read(values, errors, "min_class_10", _percentage),
        min_class_12=_read(values, errors, "min_class_12", _percentage),
        other_requirements=_read(values, errors, "other_requirements", _lines),
        other_requirements_met=values.get("other_requirements_met") == "yes",
    )
    deadline = _read(values, errors, "deadline", _date)
    pay = _read(values, errors, "pay", str)
    skills = _read(values, errors, "skills", _skills)
    notice = Notice(text, criteria, deadline, pay, skills)
    return (None if errors else notice), errors


def parse_resume_form(values: dict[str, str]) -> Resume:
    """Read my corrected resume. Every part may be blank."""
    return Resume(
        summary=" ".join(values["summary"].split()),
        education=_lines(values["education"]),
        skills=split_skills([values["skills"].replace("\n", ", ")]),
        projects=_lines(values["projects"]),
        certifications=_lines(values["certifications"]),
        name=" ".join(values.get("name", "").split()),
        contact=_lines(values.get("contact", "")),
    )


def parse_settings(
    values: dict[str, str],
) -> tuple[SearchSettings | None, dict[str, str]]:
    errors = {}
    settings = SearchSettings(
        roles=_read(values, errors, "roles", _names, required=True),
        internships_only=values["internships_only"] == "yes",
        locations=_read(values, errors, "locations", _names, required=True),
        remote=values["remote"] == "yes",
        min_monthly_pay=_read(values, errors, "min_monthly_pay", _rupees),
        exclude=_read(values, errors, "exclude", _names) or (),
        boards=_read(values, errors, "boards", _boards) or (),
    )
    return (None if errors else settings), errors


def _read(values, errors, name, parse, required=False):
    """Read one field. A blank field is None, which is not the same as 0."""
    text = values[name].strip()
    if text == "":
        if required:
            errors[name] = "This is required."
        return None
    try:
        return parse(text)
    except ValueError as error:
        errors[name] = str(error)
        return None


# One small parser for each kind of value. Each raises ValueError with a message.


def _cgpa(text: str) -> float:
    message = "Enter a number between 0 and 10, such as 6.8."
    try:
        value = float(text)
    except ValueError:
        raise ValueError(message) from None
    if not 0 <= value <= 10:  # also rejects "nan", which fails every comparison
        raise ValueError(message)
    return value


def _percentage(text: str) -> float:
    message = "Enter a percentage between 0 and 100, such as 82.5."
    try:
        value = float(text.removesuffix("%"))
    except ValueError:
        raise ValueError(message) from None
    if not 0 <= value <= 100:
        raise ValueError(message)
    return value


def _whole_number(text: str, low: int, high: int) -> int:
    message = f"Enter a whole number between {low} and {high}."
    try:
        value = int(text)
    except ValueError:
        raise ValueError(message) from None
    if not low <= value <= high:
        raise ValueError(message)
    return value


def _year(text: str) -> int:
    return _whole_number(text, 2000, 2100)


def _backlogs(text: str) -> int:
    return _whole_number(text, 0, 100)


def _date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError("Enter a real date as YYYY-MM-DD.") from None


def _rupees(text: str) -> float:
    try:
        value = float(text.replace(",", ""))
    except ValueError:
        value = -1
    if not 0 <= value <= 10_000_000:
        raise ValueError("Enter an amount in rupees a month, such as 15000.")
    return value


def _boards(text: str) -> tuple[Board, ...]:
    """Read "Company, address" lines. A board listed twice is kept once."""
    boards = {}
    for line in _lines(text):
        company, comma, address = line.rpartition(",")
        if not comma or not company.strip():
            raise ValueError(f"Write each line as Company, address. Check: {line}")
        board = parse_board(company.strip(), address)
        boards.setdefault(board.source, board)
    return tuple(boards.values())


def _names(text: str, kind: str = "name") -> tuple[str, ...]:
    """Split on commas, trim spaces, and drop blanks and repeats."""
    names = _unique(text.split(","))
    if not names:
        raise ValueError(f"Enter at least one {kind}, separated by commas.")
    return names


def _lines(text: str) -> tuple[str, ...]:
    """One item on each line, because a requirement may contain commas."""
    return _unique(text.splitlines())


def _unique(items: list[str]) -> tuple[str, ...]:
    kept = {}
    for item in items:
        if item.strip():
            kept.setdefault(item.strip().casefold(), item.strip())
    return tuple(kept.values())


def _branches(text: str) -> frozenset[str] | Branches:
    names = _names(text)
    everyone = {"all", "any", "all branches", "any branch", "any branches"}
    if not any(" ".join(name.split()).casefold() in everyone for name in names):
        return frozenset(names)
    if len(names) > 1:
        raise ValueError("Enter either All branches or a list of names, not both.")
    return Branches.ALL


def _skills(text: str) -> tuple[str, ...]:
    return _names(text, "skill")


def _years(text: str) -> tuple[int, ...]:
    return tuple(_year(year) for year in _names(text, "year"))
