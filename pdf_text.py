"""Get the text out of an uploaded PDF. No OCR."""

from io import BytesIO

from pypdf import PdfReader

MAX_BYTES = 5 * 1024 * 1024
MAX_PAGES = 20


class PdfError(Exception):
    """The PDF cannot be used. The message is written for me to read."""


def read_pdf(data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise PdfError("This PDF is larger than 5 MB. Paste the text instead.")
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise PdfError("This PDF needs a password. Paste the text instead.")
        if len(reader.pages) > MAX_PAGES:
            raise PdfError(
                f"This PDF has more than {MAX_PAGES} pages. Paste the part you need."
            )
        text = "\n".join(page.extract_text() for page in reader.pages)
    except PdfError:
        raise
    except Exception as error:  # damaged files make pypdf fail in many ways
        raise PdfError("This file could not be read as a PDF.") from error
    # Broken fonts can produce characters that cannot be saved.
    text = text.encode("utf-8", "replace").decode("utf-8").replace("\x00", "")
    if not text.strip():
        raise PdfError(
            "This PDF has no readable text. It is probably a scan, and scans are "
            "not supported yet. Type or paste the text instead."
        )
    return text
