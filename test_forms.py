import pytest

from eligibility import Branches, Criteria, Profile
from forms import parse_names, parse_notice, parse_profile

PROFILE = {
    "cgpa": "6.8",
    "branches": "CSE, Computer Science",
    "graduation_year": "2028",
    "active_backlogs": "0",
    "class_10": "82.5",
    "class_12": "79 %",
}
REQUIRED = PROFILE.keys() - {"class_10", "class_12"}
BLANK_NOTICE = {
    "original_text": "Notice text",
    "min_cgpa": "",
    "branches": "",
    "graduation_years": " ",
    "max_active_backlogs": "",
    "deadline": "",
    "pay": "",
    "skills": "",
    "min_class_10": "",
    "min_class_12": "",
    "other_requirements": " \n ",
}


def test_valid_profile():
    profile, errors = parse_profile(PROFILE)
    assert errors == {}
    assert profile == Profile(
        6.8, ("CSE", "Computer Science"), 2028, 0, 82.5, 79
    )


@pytest.mark.parametrize("name", sorted(REQUIRED))
def test_these_profile_fields_are_required(name):
    profile, errors = parse_profile(PROFILE | {name: "  "})
    assert profile is None
    assert list(errors) == [name]


@pytest.mark.parametrize(
    "name, text",
    [
        ("cgpa", "high"),
        ("cgpa", "nan"),
        ("cgpa", "inf"),
        ("cgpa", "10.1"),
        ("cgpa", "-1"),
        ("graduation_year", "28"),
        ("graduation_year", "2028.5"),
        ("active_backlogs", "-1"),
        ("branches", " , "),
        ("class_10", "101"),
        ("class_12", "good"),
    ],
)
def test_bad_profile_values_are_reported(name, text):
    profile, errors = parse_profile(PROFILE | {name: text})
    assert profile is None
    assert list(errors) == [name]


def test_branch_names_are_trimmed_and_repeats_dropped():
    profile, _ = parse_profile(PROFILE | {"branches": " CSE ,cse,, IT "})
    assert profile.branches == ("CSE", "IT")


def test_blank_criteria_become_none():
    notice, errors = parse_notice(BLANK_NOTICE)
    assert errors == {}
    assert notice.criteria == Criteria()
    assert notice.deadline is None


def test_zero_criteria_stay_zero():
    notice, _ = parse_notice(BLANK_NOTICE | {"min_cgpa": "0", "max_active_backlogs": "0"})
    assert notice.criteria.min_cgpa == 0 and notice.criteria.min_cgpa is not None
    assert notice.criteria.max_active_backlogs == 0


@pytest.mark.parametrize(
    "name, text",
    [
        ("original_text", "  "),
        ("min_cgpa", "seven"),
        ("branches", ","),
        ("graduation_years", "2027, soon"),
        ("max_active_backlogs", "none"),
        ("deadline", "2027-02-30"),
        ("min_class_10", "nan"),
        ("min_class_12", "-1"),
    ],
)
def test_bad_notice_values_are_reported(name, text):
    notice, errors = parse_notice(BLANK_NOTICE | {name: text})
    assert notice is None
    assert list(errors) == [name]


def test_all_errors_are_reported_together():
    _, errors = parse_notice(BLANK_NOTICE | {"min_cgpa": "x", "deadline": "x"})
    assert set(errors) == {"min_cgpa", "deadline"}


def test_company_and_role_are_required():
    names, errors = parse_names({"company": " Acme ", "role": "Intern"})
    assert (names, errors) == (("Acme", "Intern"), {})
    names, errors = parse_names({"company": " ", "role": ""})
    assert names is None
    assert set(errors) == {"company", "role"}


def test_notice_text_is_kept_exactly_except_for_windows_line_endings():
    notice, _ = parse_notice(BLANK_NOTICE | {"original_text": "  Hi\r\nthere \r\n"})
    assert notice.original_text == "  Hi\nthere \n"


def test_empty_year_list_message_talks_about_years():
    _, errors = parse_notice(BLANK_NOTICE | {"graduation_years": ","})
    assert errors["graduation_years"] == "Enter at least one year, separated by commas."


def test_pay_and_skills():
    notice, errors = parse_notice(
        BLANK_NOTICE | {"pay": " Rs 20,000 ", "skills": "SQL, Python, sql"}
    )
    assert errors == {}
    assert (notice.pay, notice.skills) == ("Rs 20,000", ("SQL", "Python"))
    blank, _ = parse_notice(BLANK_NOTICE)
    assert (blank.pay, blank.skills) == (None, None)


@pytest.mark.parametrize("text", ["All branches", " all ", "ANY BRANCH", "any"])
def test_all_branches_has_its_own_value(text):
    notice, errors = parse_notice(BLANK_NOTICE | {"branches": text})
    assert errors == {}
    assert notice.criteria.branches is Branches.ALL


def test_all_branches_cannot_be_mixed_with_names():
    notice, errors = parse_notice(BLANK_NOTICE | {"branches": "All branches, CSE"})
    assert notice is None
    assert "All branches" in errors["branches"]


def test_class_marks_may_be_left_out_of_the_profile():
    profile, errors = parse_profile(PROFILE | {"class_10": "", "class_12": "0"})
    assert errors == {}
    assert (profile.class_10, profile.class_12) == (None, 0)


def test_class_minimums_and_other_requirements():
    notice, errors = parse_notice(
        BLANK_NOTICE
        | {
            "min_class_10": "60%",
            "min_class_12": "0",
            "other_requirements": "No gap year, ever\r\n\r\n Age below 25 \r\nage below 25",
        }
    )
    assert errors == {}
    criteria = notice.criteria
    assert (criteria.min_class_10, criteria.min_class_12) == (60, 0)
    assert criteria.other_requirements == ("No gap year, ever", "Age below 25")
