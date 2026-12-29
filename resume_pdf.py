"""Draw a tailored resume as a one-page A4 PDF, on this laptop."""

import re
from datetime import datetime
from pathlib import Path

from fpdf import FPDF

from tailor import Content, shown

FONTS = Path("C:/Windows/Fonts")
SIZES = (10.5, 10, 9.5, 9)  # the largest that fits is used


class TooLong(Exception):
    """The resume does not fit on one page."""

    def __init__(self):
        super().__init__("The resume does not fit on one page. Remove a line and save again.")


def build_pdf(name: str, contact: tuple[str, ...], content: Content, made: datetime) -> bytes:
    """Return the PDF. The same input always gives the same file."""
    for size in SIZES:
        pdf = _draw(name, contact, content, made, size)
        try:
            if pdf.page_no() == 1:
                return bytes(pdf.output())
        finally:
            _close(pdf)
    raise TooLong


def fits_one_page(name: str, contact: tuple[str, ...], content: Content) -> bool:
    pdf = _draw(name, contact, content, datetime(2026, 1, 1), SIZES[1])
    _close(pdf)
    return pdf.page_no() == 1


def file_name(name: str) -> str:
    return "_".join(re.findall(r"[A-Za-z0-9]+", name) or ["My"]) + "_Resume.pdf"


def _close(pdf: FPDF) -> None:
    """Close the font files, which fpdf2 leaves open."""
    for font in pdf.fonts.values():
        if hasattr(font, "ttfont"):
            font.ttfont.close()


def _draw(name, contact, content: Content, made: datetime, size: float) -> FPDF:
    pdf = FPDF(format="A4")
    pdf.set_creation_date(made)
    pdf.set_title(f"{name} - Resume")
    pdf.set_margins(15, 12)
    pdf.set_auto_page_break(True, 12)
    if (FONTS / "arial.ttf").exists():
        pdf.add_font("Body", "", FONTS / "arial.ttf")
        pdf.add_font("Body", "B", FONTS / "arialbd.ttf")
        clean = str
    else:
        clean = _latin  # the built-in font lacks signs such as the rupee
    font = "Body" if clean is str else "Helvetica"
    line = size * 0.47  # line height in mm
    pdf.add_page()

    def write(text: str, style="", points=size, indent=0.0, align="L"):
        pdf.set_font(font, style, points)
        pdf.set_x(pdf.l_margin + indent)
        pdf.multi_cell(0, points * 0.47, clean(text), align=align, new_x="LMARGIN", new_y="NEXT")

    def heading(text: str):
        pdf.ln(line * 0.45)
        write(text.upper(), "B")
        pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
        pdf.ln(line * 0.25)

    def bullet(text: str):
        pdf.set_font(font, "", size)
        pdf.set_x(pdf.l_margin + 1)
        pdf.cell(3.5, line, clean("•"))
        pdf.multi_cell(0, line, clean(text), align="L", new_x="LMARGIN", new_y="NEXT")

    def show(text: str) -> str:
        return shown(text, content.show_cgpa)

    write(name, "B", size + 6, align="C")
    write(" | ".join(contact), points=size - 0.5, align="C")
    if content.summary:
        heading("Summary")
        write(show(content.summary))
    if content.education:
        heading("Education")
        for text in filter(None, map(show, content.education)):
            bullet(text)
    if content.skills:
        heading("Skills")
        write(", ".join(content.skills))
    if content.projects:
        heading("Projects")
        for project in content.projects:
            write(show(project.title), "B")
            details = " | ".join(x for x in (project.tools, project.link) if x)
            if details:
                write(show(details), points=size - 0.5)
            for text in project.bullets:
                bullet(show(text))
    if content.certifications:
        heading("Certifications")
        for text in content.certifications:
            bullet(show(text))
    return pdf


def _latin(text: str) -> str:
    for sign, plain in {"₹": "Rs ", "–": "-", "—": "-", "’": "'", "‘": "'", "•": "-", "“": '"', "”": '"'}.items():
        text = text.replace(sign, plain)
    return text.encode("latin-1", "replace").decode("latin-1")
