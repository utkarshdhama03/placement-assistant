from resume import parse_resume, split_skills

TEXT = """Asha Example
asha@example.com | 98765 43210
SUMMARY
Student who builds
small tools.
Education
B.Tech in Computer Science, Example College, 2028
CGPA: 8.1/10
Technical Skills:
Languages: Python, C++, SQL
Cloud: AWS (EC2, S3), Docker
EXPERIENCE
Intern at Shop Co
PROJECTS
Notes App | Python, FastAPI
• Built a search page that handles
long notes
• Wrote tests
Certifications
- Python Basics, Example Academy
"""


def test_each_section_is_copied_as_written():
    resume, left_out = parse_resume(TEXT)
    assert resume.summary == "Student who builds small tools."
    assert resume.education == (
        "B.Tech in Computer Science, Example College, 2028",
        "CGPA: 8.1/10",
    )
    assert resume.skills == ("Python", "C++", "SQL", "AWS (EC2, S3)", "Docker")
    assert resume.projects == (
        "Notes App | Python, FastAPI",
        "Built a search page that handles long notes",
        "Wrote tests",
    )
    assert resume.certifications == ("Python Basics, Example Academy",)
    assert left_out[-2:] == ("EXPERIENCE", "Intern at Shop Co")


def test_nothing_is_added_and_nothing_is_lost():
    resume, left_out = parse_resume(TEXT)
    words = set(TEXT.replace(",", " ").split())
    kept = set((resume.text() + " " + " ".join(left_out)).replace(",", " ").split())
    assert kept <= words
    dropped = words - kept
    assert dropped == {
        "SUMMARY", "Education", "Technical", "Skills:", "PROJECTS", "Certifications",
        "Languages:", "Cloud:", "•", "-",
    }  # fmt: skip


def test_missing_sections_are_empty_not_guessed():
    resume, left_out = parse_resume("Asha Example\nI like Python")
    assert resume.text().strip() == ""
    assert left_out == ("Asha Example", "I like Python")


def test_spaced_out_headings_and_repeated_skills():
    resume, _ = parse_resume("S K I L L S\nPython, python; SQL | Git")
    assert resume.skills == ("Python", "SQL", "Git")
    assert split_skills([]) == ()
