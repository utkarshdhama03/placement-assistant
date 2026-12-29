import pytest

from mentions import find_mentions


@pytest.mark.parametrize(
    "field, text",
    [
        ("min_cgpa", "7 CGPA needed"),
        ("min_cgpa", "C.G.P.A. of 7"),
        ("min_cgpa", "SGPA above 6"),
        ("min_class_10", "60% in 10th"),
        ("min_class_10", "60 in 10th & 12th"),
        ("min_class_10", "Class 10: 60"),
        ("min_class_10", "Xth 60%"),
        ("min_class_10", "X: 70% | XII: 65%"),
        ("min_class_10", "60% in X and XII"),
        ("min_class_10", "X/XII - 60"),
        ("min_class_10", "SSC 60"),
        ("min_class_10", "matriculation marks"),
        ("min_class_10", "60% in 10/12"),
        ("min_class_10", "60% throughout"),
        ("min_class_10", "10th result by 5 March"),
        ("min_class_12", "60% in 12th"),
        ("min_class_12", "10+2 with 60"),
        ("min_class_12", "XII 65"),
        ("min_class_12", "HSC/Diploma 60"),
        ("min_class_12", "60% in SSC and Intermediate"),
        ("min_class_12", "Intermediate marks 60%"),
        ("min_class_12", "higher secondary"),
        ("min_class_12", "60% throughout"),
        ("max_active_backlogs", "No standing arrears"),
        ("max_active_backlogs", "Backlog not allowed"),
        ("max_active_backlogs", "no back-logs"),
        ("graduation_years", "2028 batch"),
        ("graduation_years", "Batch of 2028"),
        ("graduation_years", "2027 pass-outs"),
        ("graduation_years", "Year of passing 2028"),
        ("branches", "Eligible branches"),
        ("branches", "Branch: CS"),
        ("branches", "any stream"),
        ("branches", "CSE and ECE"),
        ("other_requirements", "No gap year"),
        ("other_requirements", "no educational gap"),
        ("other_requirements", "2-year service bond"),
    ],
)
def test_requirement_words_are_found_even_across_lines(field, text):
    message = find_mentions(text.replace(" ", "\r\n"))[field]
    assert "this field is empty" in message


@pytest.mark.parametrize(
    "text",
    [
        "Apply by 10th January",
        "Interview on 12th of March",
        "January 10th, 2027",
        "Test on 10th and 12th January",
        "10th-12th Feb",
        "Apply by 10th",
        "Office: 10th floor, 12th Main, 10th Cross",
        "Our 10th anniversary",
        "Date: 10/12/2026",
        "Pay 10-12 LPA",
        "10 to 12 interns",
        "Intermediate Python and Excel",
        "intermediate level English",
        "Follow us on X",
        "Series X funding, X-ray tools",
        "Our Pune branch office, bank branch, git branch",
        "batch processing, batch size, a batch of 30",
        "data streams and stream processing",
        "We value discipline",
        "backlog grooming and sprint backlog",
        "bonding events",
        "",
    ],
)
def test_obvious_false_matches_are_ignored(text):
    assert find_mentions(text) == {}


def test_message_shows_the_words_around_the_match():
    message = find_mentions("Good day. Need 60% in 10th exam. Bye")["min_class_10"]
    assert "60% in 10th exam" in message


def test_computing_words_are_not_marks_or_a_batch():
    text = "Know TLS/SSL. Build batch and streaming jobs, and batch/real-time pipelines."
    assert find_mentions(text) == {}
