"""Choose what goes on a resume for one job. No AI, and nothing is reworded.

The master resume is the only source. I can edit the result, and check_content
then refuses any line that says something the master resume does not.
"""

import re
from dataclasses import dataclass, replace

from facts import LINK, check_text, names_in, numbers_in
from resume import Resume
from skills import find_skills, term_pattern

_CGPA = re.compile(
    r"[;,|]?\s*\(?(?:with\s+)?(?:an?\s+)?\bC?GPA\b\s*(?:of|is|:|-|–)?\s*\d+(?:\.\d+)?"
    r"(?:\s*(?:/|out of)\s*\d+(?:\.\d+)?)?\)?"
    r"|[;,|]?\s*\b\d+(?:\.\d+)?(?:\s*/\s*10(?:\.0+)?)?\s*C?GPA\b",
    re.I,
)
ASKS_CGPA = re.compile(r"\bC\.?G\.?P\.?A\b|\bGPA\b", re.I)
_SENTENCE = re.compile(
    r"(?<=[a-z0-9)%\]]\.)(?<!e\.g\.)(?<!i\.e\.)(?<!vs\.)(?<!etc\.)\s+(?=[A-Z0-9])"
)


@dataclass(frozen=True)
class Project:
    title: str
    tools: str = ""
    link: str = ""
    bullets: tuple[str, ...] = ()

    def text(self) -> str:
        return "\n".join([self.title, self.tools, *self.bullets])


@dataclass(frozen=True)
class Content:
    """What one tailored resume says, below my name and contact details."""

    summary: str
    education: tuple[str, ...]
    skills: tuple[str, ...]
    projects: tuple[Project, ...]
    certifications: tuple[str, ...]
    show_cgpa: bool = True


def split_projects(lines: tuple[str, ...]) -> tuple[Project, ...]:
    """Read "Title | tools | link | sentences" lines, each perhaps with bullets below."""
    projects: list[Project] = []
    for line in lines:
        title, *parts = [part.strip() for part in line.split("|")]
        if not parts and projects:
            last = projects[-1]
            projects[-1] = replace(last, bullets=(*last.bullets, line.strip()))
            continue
        link = next((part for part in parts if LINK.fullmatch(part)), "")
        parts = [part for part in parts if part and part != link]
        bullets: tuple[str, ...] = ()
        if parts and (len(parts) > 1 or parts[-1].endswith(".")):
            bullets = tuple(_SENTENCE.split(parts.pop()))
        projects.append(Project(title, " | ".join(parts), link, bullets))
    return tuple(projects)


def projects_to_text(projects) -> str:
    """Write projects for the form: a heading line, then one bullet on each line."""
    lines = []
    for project in projects:
        lines.append(" | ".join(x for x in (project.title, project.tools, project.link) if x))
        lines += [f"- {bullet}" for bullet in project.bullets]
    return "\n".join(lines)


def projects_from_text(text: str) -> tuple[Project, ...]:
    projects: list[Project] = []
    for line in filter(None, (line.strip() for line in text.splitlines())):
        bullet = re.match(r"[-•]\s*(.*)", line)
        if bullet and projects:
            last = projects[-1]
            projects[-1] = replace(last, bullets=(*last.bullets, bullet[1]))
            continue
        title, *parts = [part.strip() for part in line.split("|")]
        link = next((part for part in parts if LINK.fullmatch(part)), "")
        tools = " | ".join(part for part in parts if part and part != link)
        projects.append(Project(title, tools, link))
    return tuple(projects)


# Choosing


def choose(resume: Resume, job_text: str, show_cgpa: bool, fits) -> Content:
    """Put what the job asks for first, then drop from the end until it fits.

    fits(content) says whether it takes one page.
    """
    wanted = set(find_skills(job_text))
    also = [s for s in resume.skills if len(s) > 2 and term_pattern(s).search(job_text)]

    def points(text: str) -> int:
        return len(wanted & set(find_skills(text))) + sum(
            1 for skill in also if not find_skills(skill) and term_pattern(skill).search(text)
        )

    projects = [
        replace(p, bullets=tuple(sorted(p.bullets, key=points, reverse=True)))
        for p in split_projects(resume.projects)
    ]
    content = Content(
        summary=resume.summary,
        education=resume.education,
        skills=tuple(sorted(resume.skills, key=lambda s: not (s in also or points(s)))),
        projects=tuple(sorted(projects, key=lambda p: points(p.text()), reverse=True)),
        certifications=resume.certifications,
        show_cgpa=show_cgpa,
    )
    while not fits(content):
        smaller = _drop_least(content)
        if smaller is None:
            break
        content = smaller
    return content


def _drop_least(content: Content) -> Content | None:
    """Take away the least useful line. Education is never taken away."""
    projects = list(content.projects)
    for i in reversed(range(len(projects))):
        if len(projects[i].bullets) > 1:
            projects[i] = replace(projects[i], bullets=projects[i].bullets[:-1])
            return replace(content, projects=tuple(projects))
    if len(projects) > 1:
        return replace(content, projects=tuple(projects[:-1]))
    if content.certifications:
        return replace(content, certifications=content.certifications[:-1])
    return None


def left_out(content: Content, resume: Resume) -> list[str]:
    """Return the project lines and skills of the master resume that are not used."""
    used = {_same(p.title): {_same(b) for b in p.bullets} for p in content.projects}
    lines = []
    for project in split_projects(resume.projects):
        kept = used.get(_same(project.title))
        missing = [b for b in project.bullets if _same(b) not in (kept or ())]
        if kept is None or missing:
            lines += projects_to_text([replace(project, bullets=tuple(missing))]).splitlines()
    skills = {_same(s) for s in content.skills}
    unused = [s for s in resume.skills if _same(s) not in skills]
    if unused:
        lines.append("Skills: " + ", ".join(unused))
    certifications = {_same(c) for c in content.certifications}
    return lines + [c for c in resume.certifications if _same(c) not in certifications]


# CGPA


def shown(text: str, show_cgpa: bool) -> str:
    """Take the CGPA out of a line if it is hidden. Its value is never changed."""
    return text if show_cgpa else _CGPA.sub("", text).strip(" ;,|")


# Checking


def _same(text: str) -> str:
    return " ".join(text.split()).casefold()


def check_content(content: Content, resume: Resume) -> list[str]:
    """Return everything the master resume does not say. Any of these stops its use."""
    problems = []
    for name in ("education", "certifications"):
        known = {_same(line) for line in getattr(resume, name)}
        for line in getattr(content, name):
            if _same(line) not in known:
                problems.append(f"This {name} line differs from your master resume: {line}")
    skills = {_same(skill) for skill in resume.skills}
    for skill in content.skills:
        if _same(skill) not in skills:
            problems.append(f"The skill {skill} is not in your master resume.")
    problems += [f"Summary: {p}" for p in check_text(content.summary, resume.text(), "")]

    masters = {_same(p.title): p for p in split_projects(resume.projects)}
    for project in content.projects:
        master = masters.get(_same(project.title))
        if master is None:
            problems.append(f"The project {project.title} is not in your master resume.")
            continue
        if project.link and project.link != master.link:
            problems.append(f"{project.title}: the link differs from your master resume.")
        source = f"{master.text()}\n{master.link}"
        exact = {_same(bullet) for bullet in master.bullets}
        for text in (project.tools, *project.bullets):
            # Compared with this project alone, so a result cannot move to another one.
            if _same(text) not in exact and _same(text) != _same(master.tools):
                problems += [f"{project.title}: {p}" for p in _new_in(text, source)]
    if not content.show_cgpa:
        everything = [content.summary, *content.education, *content.certifications]
        everything += [text for p in content.projects for text in (p.text(),)]
        if any(ASKS_CGPA.search(shown(text, False)) for text in everything):
            problems.append("The CGPA could not be hidden in one line. Reword that line.")
    return problems


def _new_in(text: str, source: str) -> list[str]:
    problems = [
        f"the number {n} is not in this project."
        for n in sorted(numbers_in(text) - numbers_in(source))
    ]
    known = set(find_skills(source))
    problems += [f"the skill {s} is not in this project." for s in find_skills(text) if s not in known]
    words = {_same(w) for w in re.findall(r"[\w+#]+", source)}
    problems += [
        f"the name {name} is not in this project."
        for name in names_in(text)
        if not set(re.findall(r"[\w+#]+", name.casefold())) <= words and not find_skills(name)
    ]
    return problems
