"""Describe what changed between two versions of a notice."""

from difflib import ndiff

from database import NoticeVersion
from eligibility import Branches


def as_text(value) -> str:
    """Show a value the way it is typed in the form. None becomes blank."""
    if value is None:
        return ""
    if value is Branches.ALL:
        return "All branches"
    if isinstance(value, frozenset):
        return ", ".join(str(item) for item in sorted(value))
    if isinstance(value, (tuple, list)):
        return ", ".join(str(item) for item in value)
    if isinstance(value, float):
        text = str(value)
        return text if value <= 10 else text.removesuffix(".0")  # 7.0, but 60
    return str(value)


def _same(old, new) -> bool:
    """Compare two values. Capitals and extra spaces in names do not count."""

    def simplify(value):
        if not isinstance(value, (frozenset, tuple)):
            return value
        return {" ".join(str(item).split()).casefold() for item in value}

    return simplify(old) == simplify(new)


def compare(
    old: NoticeVersion, new: NoticeVersion
) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Return the changed fields as (label, old, new), and the changed text lines."""
    pairs = [
        ("Minimum CGPA", old.criteria.min_cgpa, new.criteria.min_cgpa),
        ("Branches allowed", old.criteria.branches, new.criteria.branches),
        (
            "Graduation years allowed",
            old.criteria.graduation_years,
            new.criteria.graduation_years,
        ),
        (
            "Most active backlogs allowed",
            old.criteria.max_active_backlogs,
            new.criteria.max_active_backlogs,
        ),
        (
            "Minimum class 10 percentage",
            old.criteria.min_class_10,
            new.criteria.min_class_10,
        ),
        (
            "Minimum class 12 percentage",
            old.criteria.min_class_12,
            new.criteria.min_class_12,
        ),
        (
            "Other requirements",
            old.criteria.other_requirements,
            new.criteria.other_requirements,
        ),
        ("Deadline", old.deadline, new.deadline),
        ("Pay", old.pay, new.pay),
        ("Skills", old.skills, new.skills),
    ]
    fields = [
        (label, as_text(before) or "not mentioned", as_text(after) or "not mentioned")
        for label, before, after in pairs
        if not _same(before, after)
    ]
    lines = [
        line
        for line in ndiff(old.original_text.splitlines(), new.original_text.splitlines())
        if line.startswith(("- ", "+ "))
    ]
    return fields, lines
