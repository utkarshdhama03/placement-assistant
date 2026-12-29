"""Decide whether I am eligible for an opportunity. Plain rules, no AI."""

from dataclasses import dataclass, field
from enum import Enum


class Status(Enum):
    ELIGIBLE = "eligible"
    NOT_ELIGIBLE = "not eligible"
    UNCLEAR = "unclear"
    NOT_MENTIONED = "not mentioned"  # only a note: it never changes the result


class Branches(Enum):
    """A notice can be open to every branch, which is not the same as not saying."""

    ALL = "all"


@dataclass(frozen=True)
class Profile:
    """Facts about me."""

    cgpa: float
    branches: tuple[str, ...]  # every name that counts as my branch
    graduation_year: int
    active_backlogs: int
    class_10: float | None = None  # percentages. None means I have not entered it.
    class_12: float | None = None


FIELD_LABELS = {
    "company": "company",
    "role": "role",
    "min_cgpa": "minimum CGPA",
    "branches": "branches",
    "graduation_years": "graduation years",
    "max_active_backlogs": "active backlogs",
    "min_class_10": "minimum class 10 percentage",
    "min_class_12": "minimum class 12 percentage",
    "other_requirements": "other requirements",
    "deadline": "deadline",
    "pay": "pay",
    "skills": "skills",
    "notice": "the whole notice",
}


# Flags on these fields are shown beside the field and never change the result.
NOT_CRITERIA = ("deadline", "pay")


@dataclass(frozen=True)
class Flag:
    """Something in a notice I still have to check. field is a FIELD_LABELS key."""

    field: str
    message: str
    id: int | None = field(default=None, compare=False)  # set once it is saved


@dataclass(frozen=True)
class Criteria:
    """What a notice asks for. None means the notice did not say."""

    min_cgpa: float | None = None
    branches: frozenset[str] | Branches | None = None
    graduation_years: frozenset[int] | None = None
    max_active_backlogs: int | None = None
    min_class_10: float | None = None  # percentages
    min_class_12: float | None = None
    other_requirements: tuple[str, ...] | None = None  # ones no rule here can check
    flags: tuple[Flag, ...] = ()  # the ones I have not resolved
    other_requirements_met: bool = False  # I ticked that I meet all of them


@dataclass(frozen=True)
class Check:
    """The result of one rule, with a reason I can read."""

    rule: str
    status: Status
    reason: str


def _check(rule: str, required, passed: bool, reason: str) -> Check:
    if required is None:
        reason = f"{rule}: not mentioned in the notice"
        return Check(rule, Status.NOT_MENTIONED, reason)
    status = Status.ELIGIBLE if passed else Status.NOT_ELIGIBLE
    return Check(rule, status, f"{rule}: {reason}")


def _matching_branches(mine: tuple[str, ...], wanted: frozenset[str]) -> list[str]:
    """Return my branch names that the notice lists, ignoring case and outer spaces."""
    wanted_names = {name.strip().casefold() for name in wanted}
    return [name.strip() for name in mine if name.strip().casefold() in wanted_names]


def _check_marks(rule: str, minimum: float | None, mine: float | None) -> Check:
    if minimum is not None and mine is None:
        reason = f"{rule}: need {minimum:g}%, but this is not in your profile"
        return Check(rule, Status.UNCLEAR, reason)
    passed = minimum is not None and mine >= minimum
    reason = "" if minimum is None else f"need {minimum:g}%, have {mine:g}%"
    return _check(rule, minimum, passed, reason)


def check_all(profile: Profile, criteria: Criteria) -> list[Check]:
    """Run every rule and return one result for each."""
    c = criteria
    if c.branches is Branches.ALL:
        branch_passed, branch_reason = True, "open to all branches"
    else:
        wanted = c.branches or frozenset()
        matched = _matching_branches(profile.branches, wanted)
        branch_passed = bool(matched)
        mine = (
            f"matched {', '.join(matched)}"
            if matched
            else f"have {', '.join(profile.branches)}"
        )
        branch_reason = f"need one of {sorted(wanted)}, {mine}"
    checks = [
        _check(
            "CGPA",
            c.min_cgpa,
            c.min_cgpa is not None and profile.cgpa >= c.min_cgpa,
            f"need {c.min_cgpa}, have {profile.cgpa}",
        ),
        _check(
            "Branch",
            c.branches,
            branch_passed,
            branch_reason,
        ),
        _check(
            "Graduation year",
            c.graduation_years,
            c.graduation_years is not None
            and profile.graduation_year in c.graduation_years,
            f"need one of {sorted(c.graduation_years or [])}, "
            f"have {profile.graduation_year}",
        ),
        _check(
            "Active backlogs",
            c.max_active_backlogs,
            c.max_active_backlogs is not None
            and profile.active_backlogs <= c.max_active_backlogs,
            f"at most {c.max_active_backlogs} allowed, have {profile.active_backlogs}",
        ),
        _check_marks("Class 10", c.min_class_10, profile.class_10),
        _check_marks("Class 12", c.min_class_12, profile.class_12),
        *(
            Check(
                "Other requirement",
                Status.ELIGIBLE if c.other_requirements_met else Status.UNCLEAR,
                f"Other requirement: {text}. "
                + (
                    "You ticked that you meet this"
                    if c.other_requirements_met
                    else "The app cannot check this"
                ),
            )
            for text in c.other_requirements or ()
        ),
        *(
            Check(
                "Flag",
                Status.UNCLEAR,
                f"Check {FIELD_LABELS.get(flag.field, flag.field)}: {flag.message}",
            )
            for flag in c.flags
            if flag.field not in NOT_CRITERIA
        ),
    ]
    if all(check.status is Status.NOT_MENTIONED for check in checks):
        reason = "The notice states no criteria"
        checks.insert(0, Check("Criteria", Status.UNCLEAR, reason))
    return checks


def overall(checks: list[Check]) -> Status:
    """One failure rejects. Otherwise, anything I must check makes it unclear.

    Eligible needs at least one rule that I pass. Notes do not count either way.
    """
    statuses = {check.status for check in checks}
    if Status.NOT_ELIGIBLE in statuses:
        return Status.NOT_ELIGIBLE
    if Status.UNCLEAR in statuses or Status.ELIGIBLE not in statuses:
        return Status.UNCLEAR
    return Status.ELIGIBLE


def became_eligible(profile: Profile, old: Criteria, new: Criteria) -> bool:
    """True when a revised notice makes me eligible and the old one did not."""
    before = overall(check_all(profile, old))
    after = overall(check_all(profile, new))
    return before is not Status.ELIGIBLE and after is Status.ELIGIBLE


if __name__ == "__main__":
    # Made-up values: replace them with your own.
    me = Profile(
        cgpa=6.8,
        branches=("CSE", "Computer Science"),
        graduation_year=2028,
        active_backlogs=0,
        class_10=82.5,
        class_12=75,
    )
    first = Criteria(7.0, frozenset({"CSE", "IT"}), frozenset({2028}), 0, 60, 60)
    revised = Criteria(6.5, frozenset({"CSE", "IT"}), frozenset({2028}), 0, 60, 60)

    for name, criteria in [("First notice", first), ("Revised notice", revised)]:
        checks = check_all(me, criteria)
        print(f"{name}: {overall(checks).value}")
        for check in checks:
            print(f"  [{check.status.value}] {check.reason}")
    print("Newly eligible:", became_eligible(me, first, revised))
