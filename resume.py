"""Turn the text of my resume into sections. Plain code, so nothing is invented.

Every item is copied from the PDF. Text that fits no section is returned as well,
so nothing is lost without me seeing it.
"""

import re
from dataclasses import dataclass

_HEADINGS = {
    "summary": "summary|professional summary|career summary|profile|about|about me|"
    "objective|career objective",
    "education": "education|academics|academic background|academic details|"
    "educational qualifications?|academic qualifications?",
    "skills": "skills|technical skills|core skills|key skills|skills summary|"
    "skills and tools|technologies|technical proficiency|tech stack",
    "projects": "projects|personal projects|academic projects|key projects|"
    "technical projects|selected projects",
    "certifications": "certifications?|certificates|licenses and certifications|"
    "courses and certifications|certifications and courses|"
    "certifications and training|certifications and achievements",
}
# Headings that end a section but have no place in the app.
_OTHER = (
    "experience|work experience|professional experience|internships?|"
    "internship experience|achievements|awards|honou?rs|honou?rs and awards|"
    "achievements and awards|awards and achievements|activities|"
    "extracurricular activities|extra curricular activities|leadership|"
    "positions? of responsibility|volunteering|volunteer experience|publications|"
    "languages|interests|hobbies|hobbies and interests|coursework|"
    "relevant coursework|courses|contact|links|references|declaration|"
    "personal details|strengths"
)
_BULLET = re.compile(r"^\s*(?:[•●▪◦‣∙·■*\uf0b7]|[-–—](?=\s))\s*")


@dataclass(frozen=True)
class Resume:
    """Each item is one line of text, as written in the resume."""

    summary: str = ""
    education: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    projects: tuple[str, ...] = ()
    certifications: tuple[str, ...] = ()
    name: str = ""
    contact: tuple[str, ...] = ()  # phone, email and links, as the resume shows them

    def text(self) -> str:
        """Everything except my name and contact details."""
        parts = [self.summary]
        for part in (self.education, self.skills, self.projects, self.certifications):
            parts += part
        return "\n".join(parts)


SECTIONS = ["summary", "education", "skills", "projects", "certifications"]
_CONTACT = re.compile(
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\+?\d[\d\s()-]{8,}\d|(?:https?://)?(?:www\.)?[\w-]+(?:\.[\w-]+)+/\S+"
)


def _heading(line: str) -> str | None:
    """Return the section this line starts, "other", or None for normal text."""
    words = _BULLET.sub("", line).strip().strip(":").replace("&", " and ")
    # Some PDFs put spaces between the letters: "S K I L L S".
    if re.fullmatch(r"(?:\w ){3,}\w", words):
        words = words.replace(" ", "")
    words = re.sub(r"[\s/-]+", " ", words).casefold().strip()
    for name, pattern in _HEADINGS.items():
        if re.fullmatch(pattern, words):
            return name
    return "other" if re.fullmatch(_OTHER, words) else None


def _items(lines: list[str]) -> tuple[str, ...]:
    """Make one item of each line, and join a bullet that runs over two lines."""
    items: list[str] = []
    in_bullet = False
    for line in lines:
        text = " ".join(_BULLET.sub("", line).split())
        if not text:
            continue
        bullet = bool(_BULLET.match(line))
        # The rest of a wrapped bullet starts in lower case.
        if in_bullet and not bullet and (text[0].islower() or items[-1][-1] in ",-–"):
            items[-1] += " " + text
            continue
        items.append(text)
        in_bullet = bullet
    return tuple(items)


def split_skills(lines) -> tuple[str, ...]:
    """Split "Languages: Python, SQL" into skills. Commas in brackets stay."""
    kept: dict[str, str] = {}
    for line in lines:
        line = re.sub(r"^[^:,()]{1,40}:\s*", "", line)
        for skill in re.split(r"[,;|•](?![^()]*\))", line):
            skill = skill.strip(" .")
            if skill:
                kept.setdefault(skill.casefold(), skill)
    return tuple(kept.values())


def parse_resume(text: str) -> tuple[Resume, tuple[str, ...]]:
    """Return the resume and the lines that were left out."""
    sections: dict[str, list[str]] = {name: [] for name in SECTIONS}
    left_out: list[str] = []
    started = False
    top: list[str] = []  # the lines before the first heading
    current = left_out  # the name and contact details come before any heading
    for line in text.splitlines():
        name = _heading(line)
        started = started or name is not None
        if name is None:
            current.append(line)
            if current is left_out and not started:
                top.append(line)
        elif name == "other":
            current = left_out
            current.append(line)
        else:
            current = sections[name]
    resume = Resume(
        summary=" ".join(" ".join(sections["summary"]).split()),
        education=_items(sections["education"]),
        skills=split_skills(_items(sections["skills"])),
        projects=_items(sections["projects"]),
        certifications=_items(sections["certifications"]),
        name=_name(top),
        contact=tuple(c.strip() for line in top for c in _CONTACT.findall(line)),
    )
    return resume, _items(left_out)


def _name(top: list[str]) -> str:
    """The name is what comes before any contact detail on the first line."""
    first = next((line for line in top if line.strip()), "")
    return " ".join(_CONTACT.split(first)[0].strip(" |,•").split())
