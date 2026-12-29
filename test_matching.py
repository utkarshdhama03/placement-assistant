from dataclasses import replace
from datetime import date

import pytest

from eligibility import Profile, Status, check_all, overall
from found import DEFAULTS
from matching import (
    PARTIAL,
    company_key,
    criteria_of,
    experience_asked,
    fits,
    fits_place,
    is_ai_role,
    not_suitable,
    role_match,
    same_place,
    score,
)
from skills import compare_skills, find_skills
from sources import Job

ME = Profile(7.5, ("CSE",), 2028, 0, 80, 80)
JOB = Job(
    "lever:acme", "1", "Acme", "Python Intern", "Bengaluru, India", "", "https://a.example/1"
)
TODAY = date(2027, 1, 5)


@pytest.mark.parametrize(
    "location, remote, expected",
    [
        ("Bangalore", False, True),
        ("Remote - India", True, True),
        ("Remote", True, True),
        ("Remote Globally", True, True),
        ("Remote - US", True, False),
        ("Remote, Canada", True, False),
        ("Indiana, USA", False, False),
        ("London; Pune", False, True),
        ("", False, False),
    ],
)
def test_place(location, remote, expected):
    assert fits_place(replace(JOB, location=location, remote=remote), DEFAULTS) is expected


def test_remote_can_be_left_out_and_a_city_matches_its_other_name():
    remote = replace(JOB, location="Remote - India", remote=True)
    assert not fits_place(remote, replace(DEFAULTS, remote=False))
    only = replace(DEFAULTS, locations=("Bangalore",))
    assert fits_place(JOB, only)
    assert not fits_place(replace(JOB, location="Pune, India"), only)


@pytest.mark.parametrize(
    "title, description, expected",
    [
        ("AI/ML Intern", "", "title"),
        ("Back-End Developer Intern", "", "title"),
        ("Software Engineer Intern", "You will use Python.", "description"),
        ("Software Engineer Intern", "You will use Java.", None),
        ("Talent Acquisition Intern", "Our company works on AI.", None),
        ("Retail Intern", "", None),  # "ai" inside another word
    ],
)
def test_role(title, description, expected):
    job = replace(JOB, title=title, description=description)
    assert role_match(job, DEFAULTS) == expected


def test_excluded_words_and_minimum_pay():
    assert fits(JOB, DEFAULTS)
    assert not fits(replace(JOB, title="Sr. Python Developer"), DEFAULTS)
    paid = replace(DEFAULTS, min_monthly_pay=15000)
    assert fits(JOB, paid)  # not stated is not the same as too low
    assert not fits(replace(JOB, monthly_pay=10000), paid)
    assert fits(replace(JOB, monthly_pay=15000), paid)


# Requirements


def judged(text, **changes):
    job = replace(JOB, description=text, **changes)
    return overall(check_all(ME, criteria_of(job)))


def test_stated_criteria_are_read_and_decide():
    text = "CGPA 7 and above. 2027 or 2028 batch."
    criteria = criteria_of(replace(JOB, description=text))
    assert criteria.min_cgpa == 7
    assert criteria.graduation_years == {2027, 2028}
    assert judged(text) is Status.ELIGIBLE
    assert judged("CGPA 8 and above. 2027 graduates only.") is Status.NOT_ELIGIBLE


def test_part_of_a_description_is_always_unclear():
    for text in ("CGPA 6 and above. 2028 batch", "CGPA 9 and above. 2025 batch"):
        assert judged(text, partial=True) is Status.UNCLEAR
    [flag] = criteria_of(replace(JOB, partial=True)).flags
    assert flag.message == PARTIAL


@pytest.mark.parametrize(
    "text",
    [
        "2027 batch or later. 7 CGPA",
        "7 CGPA for CSE and 8 CGPA for others",
        "6 CGPA. Branches: Circuital only",
        "6 CGPA and 60% in 12th",
        "6 CGPA. 2+ years of experience in Python",
        "We like curious people.",
    ],
)
def test_anything_not_read_safely_is_unclear(text):
    assert judged(text) is Status.UNCLEAR


def test_a_range_of_years_includes_those_between():
    criteria = criteria_of(replace(JOB, description="2026-2028 batch"))
    assert criteria.graduation_years == {2026, 2027, 2028}


@pytest.mark.parametrize(
    "text, years",
    [
        ("3+ years of professional experience", 3),
        ("2-4 years experience", 2),
        ("5+ years in ML systems", 5),
        ("at least 2 years working with LLMs", 2),
        ("0-1 years of experience", 0),
        ("Over the last 17 years, we grew", 0),
        ("Two years of relevant experience", 2),
        ("Experience: 3-5 years", 3),
        ("Experience required: minimum 2 yrs", 2),
        ("1 year(s) experience", 1),
        ("0 to 2 years of experience", 0),
        ("1+ years of experience in SQL. 4+ years of experience in Python", 4),
        ("Our ideal candidate has 5+ years of experience", 5),
        ("You are an engineer with over 5 years of experience", 5),
        ("5+ years of experience required, PhD preferred", 5),
        ("Our team has 20 years of combined experience", 0),
        ("Our founders have 10+ years of experience", 0),
        ("Up to 2 years of experience", 0),
        ("3+ years of experience is a plus", 0),
        ("Preferably 3+ years of experience", 0),
        ("At least two years of college completed", 0),
        ("At least 2 years remaining until graduation", 0),
        ("3+ years of experience and a Bachelor's degree", 3),
        ("You must be at least 18 years old", 0),
        ("What we want • 3–6 years in backend engineering", 3),
        ("6 plus years of experience", 6),
        ("More than 2 years of relevant industry exposure", 2),
        ("0-1 years in software development", 0),
        ("Our plan for the next 3-5 years", 0),
    ],
)
def test_experience_asked(text, years):
    assert experience_asked(text)[0] == years


def test_not_suitable_gives_every_reason_with_its_words():
    job = replace(JOB, description="9 CGPA. 3+ years of experience in Python.")
    checks = check_all(ME, criteria_of(job))
    groups = dict(not_suitable(job, checks))
    assert "3+ years of experience" in groups["ask for 2 or more years of experience"]
    assert "need a higher CGPA" in groups
    one_year = replace(JOB, description="7 CGPA. 1 year of experience.")
    assert not_suitable(one_year, check_all(ME, criteria_of(one_year))) == []
    # Years count even in part of a description, where nothing else is read.
    assert not_suitable(replace(job, partial=True), []) != []


def test_a_small_indian_town_in_an_alert_counts_as_india():
    town = replace(JOB, source="gmail:naukri", location="Hosur")
    assert fits_place(town, DEFAULTS)
    assert not fits_place(replace(town, source="lever:acme"), DEFAULTS)
    assert not fits_place(town, replace(DEFAULTS, locations=("Pune",)))


# Skills and order


def test_skills_are_split_into_matching_and_missing():
    job = "Python, C++, React.js and Streamlit. We excel at going fast. Rest well."
    matched, missing = compare_skills(job, "Python, Streamlit", ("Python", "Streamlit"))
    assert matched == ["Python", "Streamlit"]
    assert missing == ["C++", "React"]


@pytest.mark.parametrize("text", ["JavaScript", "MySQL", "go to market", "Objective-C", "R&D"])
def test_similar_words_are_not_other_skills(text):
    assert not {"Java", "SQL", "Go", "C", "R"} & set(find_skills(text))


def test_better_matches_come_first():
    def points(job=JOB, status=Status.UNCLEAR, matched=("a",), missing=("b",)):
        return score(job, DEFAULTS, (status, []), list(matched), list(missing), TODAY)

    usual = points()
    assert points(status=Status.ELIGIBLE) > usual > points(status=Status.NOT_ELIGIBLE)
    assert points(matched=("a", "c")) > usual
    assert points(replace(JOB, internship=True)) > usual
    assert points(replace(JOB, description="4+ years of experience")) < usual
    assert points(replace(JOB, partial=True)) < usual
    today, older = (points(replace(JOB, posted=d)) for d in (TODAY, date(2026, 12, 25)))
    assert today > older > usual
    twice, often = (score(JOB, DEFAULTS, None, [], [], TODAY, times=n) for n in (2, 9))
    assert score(JOB, DEFAULTS, None, [], [], TODAY) > twice > often


@pytest.mark.parametrize(
    "title, expected",
    [
        ("AI Agent Development", True), ("LLM Engineer Intern", True), ("AI/ML", True),
        ("GenAI Intern", True), ("Generative AI", True), ("Machine Learning Intern", True),
        ("Python Development", False), ("Backend Developer", False), ("HTML Email Intern", False),
    ],
)  # fmt: skip
def test_ai_roles_are_told_from_general_ones(title, expected):
    assert is_ai_role(replace(JOB, title=title)) is expected


def test_names_of_one_company_and_place():
    assert company_key("Razorpay Software Private Limited") == company_key("Razorpay")
    assert company_key("Software Solutions") != ""
    assert same_place("Bengaluru", "Bangalore, Karnataka")
    assert same_place("India", "Pune")
    assert not same_place("Mumbai", "Pune")


def test_one_matching_skill_is_not_a_perfect_match():
    one = score(JOB, DEFAULTS, None, ["a"], [], TODAY)
    several = score(JOB, DEFAULTS, None, ["a", "b", "c", "d"], ["e"], TODAY)
    assert several > one
