from dataclasses import replace

import pytest

from eligibility import Branches, Criteria, Flag, Profile, Status, became_eligible, check_all, overall

ME = Profile(
    cgpa=6.8,
    branches=("CSE", "Computer Science"),
    graduation_year=2028,
    active_backlogs=0,
    class_10=82.5,
    class_12=60,
)
OPEN_TO_ME = Criteria(
    min_cgpa=6.5,
    branches=frozenset({"CSE", "IT"}),
    graduation_years=frozenset({2028}),
    max_active_backlogs=0,
    min_class_10=60,
    min_class_12=60,
)


def result(profile, criteria):
    return overall(check_all(profile, criteria))


def test_eligible_when_every_rule_passes():
    assert result(ME, OPEN_TO_ME) is Status.ELIGIBLE


def test_cgpa_exactly_at_the_minimum_passes():
    assert result(replace(ME, cgpa=6.5), OPEN_TO_ME) is Status.ELIGIBLE


@pytest.mark.parametrize(
    "change",
    [
        {"cgpa": 6.4},
        {"branches": ("ME",)},
        {"graduation_year": 2027},
        {"active_backlogs": 1},
        {"class_10": 59.9},
        {"class_12": 59.9},
    ],
)
def test_one_failed_rule_rejects(change):
    assert result(replace(ME, **change), OPEN_TO_ME) is Status.NOT_ELIGIBLE


@pytest.mark.parametrize(
    "name",
    [
        "min_cgpa",
        "branches",
        "graduation_years",
        "max_active_backlogs",
        "min_class_10",
        "min_class_12",
    ],
)
def test_a_requirement_the_notice_does_not_mention_is_only_a_note(name):
    criteria = replace(OPEN_TO_ME, **{name: None})
    assert result(ME, criteria) is Status.ELIGIBLE
    notes = [c for c in check_all(ME, criteria) if c.status is Status.NOT_MENTIONED]
    assert len(notes) == 1


def test_a_notice_with_no_criteria_at_all_is_unclear():
    checks = check_all(ME, Criteria())
    assert overall(checks) is Status.UNCLEAR
    assert any("states no criteria" in c.reason for c in checks)
    assert overall([]) is Status.UNCLEAR


def test_an_unresolved_flag_makes_the_result_unclear():
    criteria = replace(OPEN_TO_ME, flags=(Flag("min_class_12", "Look again."),))
    assert result(ME, criteria) is Status.UNCLEAR
    reasons = [c.reason for c in check_all(ME, criteria)]
    assert "Check minimum class 12 percentage: Look again." in reasons
    assert result(replace(ME, cgpa=5), criteria) is Status.NOT_ELIGIBLE


def test_a_revision_with_an_unresolved_flag_did_not_make_me_eligible():
    old = replace(OPEN_TO_ME, min_cgpa=7.0)
    flagged = replace(OPEN_TO_ME, flags=(Flag("branches", "Look again."),))
    assert not became_eligible(ME, old, flagged)


def test_failure_beats_missing_information():
    criteria = replace(OPEN_TO_ME, min_cgpa=None, branches=frozenset({"ME"}))
    assert result(ME, criteria) is Status.NOT_ELIGIBLE


def test_zero_backlogs_allowed_is_a_rule_not_missing_information():
    checks = check_all(ME, OPEN_TO_ME)
    backlog = next(c for c in checks if c.rule == "Active backlogs")
    assert backlog.status is Status.ELIGIBLE


def branch_check(mine, wanted):
    profile = replace(ME, branches=mine)
    criteria = replace(OPEN_TO_ME, branches=frozenset(wanted))
    return next(c for c in check_all(profile, criteria) if c.rule == "Branch")


def test_any_one_of_my_branch_names_is_enough_and_the_reason_shows_it():
    check = branch_check(("CSE", "Computer Science"), {"Computer Science", "IT"})
    assert check.status is Status.ELIGIBLE
    assert "matched Computer Science" in check.reason


def test_branch_ignores_case_and_outer_spaces():
    check = branch_check((" cse ",), {"CSE  "})
    assert check.status is Status.ELIGIBLE
    assert "matched cse" in check.reason


def test_branch_needs_the_whole_name_to_match():
    assert branch_check(("CS",), {"CSE"}).status is Status.NOT_ELIGIBLE


def test_failed_branch_reason_shows_my_names():
    check = branch_check(("CSE", "Computer Science"), {"ME"})
    assert check.status is Status.NOT_ELIGIBLE
    assert "have CSE, Computer Science" in check.reason


def test_lowered_cgpa_makes_me_newly_eligible():
    old = replace(OPEN_TO_ME, min_cgpa=7.0)
    assert became_eligible(ME, old, OPEN_TO_ME)


def test_no_alert_if_i_was_already_eligible():
    strong = replace(ME, cgpa=8.2)
    old = replace(OPEN_TO_ME, min_cgpa=7.0)
    assert not became_eligible(strong, old, OPEN_TO_ME)


def test_all_branches_passes_everyone_and_is_not_the_same_as_unknown():
    for mine in (("CSE",), ("Mining",)):
        profile = replace(ME, branches=mine)
        criteria = replace(OPEN_TO_ME, branches=Branches.ALL)
        check = next(c for c in check_all(profile, criteria) if c.rule == "Branch")
        assert check.status is Status.ELIGIBLE
        assert "all branches" in check.reason
    [note] = [
        c
        for c in check_all(ME, replace(OPEN_TO_ME, branches=None))
        if c.status is Status.NOT_MENTIONED
    ]
    assert note.rule == "Branch"


@pytest.mark.parametrize("name", ["class_10", "class_12"])
def test_marks_missing_from_my_profile_are_unclear_and_never_eligible(name):
    profile = replace(ME, **{name: None})
    assert result(profile, OPEN_TO_ME) is Status.UNCLEAR
    reasons = [c.reason for c in check_all(profile, OPEN_TO_ME)]
    assert any("need 60%" in r and "not in your profile" in r for r in reasons)


def test_a_minimum_of_zero_marks_is_a_rule_and_not_missing():
    zero = replace(OPEN_TO_ME, min_class_10=0, min_class_12=0)
    assert result(replace(ME, class_10=0, class_12=0), zero) is Status.ELIGIBLE


def test_other_requirements_make_the_result_unclear_and_are_shown():
    criteria = replace(OPEN_TO_ME, other_requirements=("No gap year", "Age below 25"))
    assert result(ME, criteria) is Status.UNCLEAR
    reasons = " ".join(c.reason for c in check_all(ME, criteria))
    assert "No gap year" in reasons and "Age below 25" in reasons


def test_failure_beats_an_other_requirement():
    criteria = replace(OPEN_TO_ME, other_requirements=("No gap year",))
    assert result(replace(ME, cgpa=5), criteria) is Status.NOT_ELIGIBLE


def test_deadline_and_pay_flags_do_not_change_the_result():
    flags = (Flag("deadline", "No year."), Flag("pay", "Look again."))
    flagged = replace(OPEN_TO_ME, flags=flags)
    assert check_all(ME, flagged) == check_all(ME, OPEN_TO_ME)
    assert became_eligible(ME, replace(OPEN_TO_ME, min_cgpa=7.0), flagged)


def test_other_requirements_i_ticked_as_met_no_longer_make_it_unclear():
    met = replace(
        OPEN_TO_ME, other_requirements=("No gap year",), other_requirements_met=True
    )
    assert result(ME, met) is Status.ELIGIBLE
    assert result(replace(ME, cgpa=5), met) is Status.NOT_ELIGIBLE
    assert any("No gap year" in c.reason for c in check_all(ME, met))
