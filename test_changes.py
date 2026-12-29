from dataclasses import replace
from datetime import date, datetime

import pytest

from changes import as_text, compare
from database import NoticeVersion
from eligibility import Branches, Criteria


def version(text="Same", deadline=None, **criteria):
    return NoticeVersion(1, text, Criteria(**criteria), deadline, datetime(2027, 1, 1))


def test_nothing_changed():
    assert compare(version(min_cgpa=7.0), version(min_cgpa=7.0)) == ([], [])


def test_changed_fields_show_old_and_new():
    old = version(min_cgpa=7.0, branches=frozenset({"IT", "CSE"}))
    new = version(min_cgpa=6.5, branches=frozenset({"CSE"}), deadline=date(2027, 2, 1))
    fields, _ = compare(old, new)
    assert fields == [
        ("Minimum CGPA", "7.0", "6.5"),
        ("Branches allowed", "CSE, IT", "CSE"),
        ("Deadline", "not mentioned", "2027-02-01"),
    ]


def test_none_to_zero_is_a_change():
    fields, _ = compare(version(), version(max_active_backlogs=0))
    assert fields == [("Most active backlogs allowed", "not mentioned", "0")]


def test_changed_text_lists_only_added_and_removed_lines():
    _, lines = compare(version("Hi\nNeed 7.0\nBye"), version("Hi\nNeed 6.5\nBye"))
    assert lines == ["- Need 7.0", "+ Need 6.5"]


def test_branch_capitals_and_spaces_are_not_a_change():
    old = version(branches=frozenset({"CSE", "Computer  Science"}))
    new = version(branches=frozenset({" cse", "computer science"}))
    assert compare(old, new) == ([], [])


def test_naming_no_branches_is_different_from_a_real_list():
    fields, _ = compare(version(), version(branches=frozenset({"CSE"})))
    assert fields == [("Branches allowed", "not mentioned", "CSE")]


def test_pay_and_skills_changes_are_shown():
    old = replace(version(), pay="10k", skills=("SQL", "Python"))
    new = replace(version(), pay="12k", skills=("python", "sql"))
    fields, _ = compare(old, new)
    assert fields == [("Pay", "10k", "12k")]


def test_change_to_all_branches_is_shown():
    old, new = version(branches=frozenset({"CSE"})), version(branches=Branches.ALL)
    assert compare(old, new)[0] == [("Branches allowed", "CSE", "All branches")]
    assert compare(version(), new)[0] == [
        ("Branches allowed", "not mentioned", "All branches")
    ]


def test_class_marks_and_other_requirements_changes_are_shown():
    old = version(min_class_10=60, other_requirements=("No gap year",))
    new = version(min_class_10=65, min_class_12=0)
    assert compare(old, new)[0] == [
        ("Minimum class 10 percentage", "60", "65"),
        ("Minimum class 12 percentage", "not mentioned", "0"),
        ("Other requirements", "No gap year", "not mentioned"),
    ]


@pytest.mark.parametrize(
    "value, text", [(7.0, "7.0"), (7.25, "7.25"), (60.0, "60"), (82.55, "82.55"), (0.0, "0.0")]
)
def test_numbers_keep_every_digit(value, text):
    assert as_text(value) == text
