from io import BytesIO

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

import pdf_text
from pdf_text import PdfError, read_pdf


def make_pdf(*pages, password=None):
    """Build a small PDF with one line of text on each page."""
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    for text in pages:
        page = writer.add_blank_page(300, 300)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 20 200 Td ({text}) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    if password:
        writer.encrypt(password, algorithm="RC4-128")
    file = BytesIO()
    writer.write(file)
    return file.getvalue()


def test_text_of_every_page_is_read():
    assert read_pdf(make_pdf("Need 7.0 CGPA", "Apply soon")).split("\n") == [
        "Need 7.0 CGPA",
        "Apply soon",
    ]


@pytest.mark.parametrize(
    "data, message",
    [
        (make_pdf(""), "no readable text"),
        (b"not a pdf", "could not be read"),
        (b"", "could not be read"),
        (make_pdf("Hi")[:200], "could not be read"),
        (make_pdf("Hi", password="secret"), "password"),
        (make_pdf(*["Hi"] * (pdf_text.MAX_PAGES + 1)), "pages"),
        (b"x" * (pdf_text.MAX_BYTES + 1), "larger than 5 MB"),
    ],
    ids=["scan", "not-pdf", "empty", "cut-off", "locked", "long", "big"],
)
def test_unusable_files_get_a_clear_message(data, message):
    with pytest.raises(PdfError, match=message):
        read_pdf(data)
