"""Turn a saved resume (PDF or DOCX) into clean text. No Flask imports and
no AI: this is plain text extraction (step 3). There is no OCR, so a scanned
resume is reported as "no readable text".

The PDF and DOCX libraries are imported inside the functions so the app
still starts if one is missing; the failure then shows up as a clear message
when someone uploads that file type.

Resume text is personal data, so it is never logged here.
"""
import re
from dataclasses import dataclass
from pathlib import Path

# Fewer characters than this after cleaning means the file has no text layer.
MIN_TEXT_CHARS = 50
# Longer text is cut and flagged. Later steps send this text to an AI model.
MAX_STORED_CHARS = 60_000
# A huge PDF must not hang the app, so only this many pages are read.
MAX_PDF_PAGES = 30
MAX_TABLE_DEPTH = 3

MSG_CORRUPTED = (
    "We couldn't read this file. It may be damaged. "
    "Save it again as a PDF or DOCX and upload the new copy."
)
MSG_ENCRYPTED = "This PDF is password-protected. Remove the password and upload it again."
MSG_NO_TEXT = (
    "We couldn't find readable text in this file. It may be a scan or an image. "
    "Upload a text-based resume (a PDF or DOCX saved from a word processor)."
)
MSG_PDF_UNAVAILABLE = (
    "Reading PDF files is not available on this server right now. "
    "Try a DOCX file instead."
)
MSG_DOCX_UNAVAILABLE = (
    "Reading DOCX files is not available on this server right now. "
    "Try a PDF file instead."
)


class ResumeParseError(Exception):
    """The file cannot be turned into text. `message` is safe to show."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


class CorruptedFileError(ResumeParseError):
    pass


class EncryptedFileError(ResumeParseError):
    pass


class NoReadableTextError(ResumeParseError):
    pass


class ParserUnavailableError(ResumeParseError):
    """A required library is not installed (see requirements.txt)."""


@dataclass(frozen=True)
class ExtractionResult:
    text: str
    truncated: bool  # True if the text (or the page count) was cut short


# --- cleaning ---------------------------------------------------------------

# NUL, other C0 controls (tab, line feed and the line-break characters are
# handled separately), DEL, C1 controls, zero-width and bidi marks.
_STRIP_RE = re.compile(
    "[\x00-\x08\x0e-\x1f\x7f-\x9f​-‏‪-‮⁠﻿]"
)
_LINE_BREAK_RE = re.compile("[\x0b\x0c  \x85]")
_SPACES_RE = re.compile(r"[ \t\xa0 -   　]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")


def clean_text(raw):
    """Remove control characters and normalise whitespace.

    Line breaks are kept (a resume's layout matters to the AI) but runs of
    spaces collapse and three or more blank lines become one blank line."""
    text = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    text = _LINE_BREAK_RE.sub("\n", text)
    text = _STRIP_RE.sub("", text)
    lines = (_SPACES_RE.sub(" ", line).strip() for line in text.split("\n"))
    return _BLANK_LINES_RE.sub("\n\n", "\n".join(lines)).strip()


def finish(raw, truncated=False):
    """Clean, check and cap the text. Raises NoReadableTextError when there
    is (almost) nothing to read."""
    text = clean_text(raw)
    if len(text) < MIN_TEXT_CHARS:
        raise NoReadableTextError(MSG_NO_TEXT)
    if len(text) > MAX_STORED_CHARS:
        text = text[:MAX_STORED_CHARS].rstrip()
        truncated = True
    return ExtractionResult(text=text, truncated=truncated)


# --- entry point ------------------------------------------------------------

def extract_text(path):
    """Extract text from the saved file at `path`, chosen by its extension
    (the extension was already checked against the content on upload)."""
    suffix = Path(path).suffix.lower()
    if suffix == ".pdf":
        return _extract_pdf(path)
    if suffix == ".docx":
        return _extract_docx(path)
    raise CorruptedFileError(MSG_CORRUPTED)


# --- PDF --------------------------------------------------------------------

def _import_pymupdf():
    try:
        import pymupdf  # current import name
        return pymupdf
    except ImportError:
        pass
    try:
        import fitz  # older PyMuPDF releases
        return fitz
    except ImportError:
        raise ParserUnavailableError(MSG_PDF_UNAVAILABLE) from None


def _extract_pdf(path):
    pymupdf = _import_pymupdf()
    try:
        doc = pymupdf.open(str(path))
    except Exception as exc:  # PyMuPDF raises several error types for bad files
        raise CorruptedFileError(MSG_CORRUPTED) from exc
    try:
        if doc.needs_pass:
            raise EncryptedFileError(MSG_ENCRYPTED)
        page_count = doc.page_count
        if page_count == 0:
            raise CorruptedFileError(MSG_CORRUPTED)
        parts = []
        total = 0
        truncated = page_count > MAX_PDF_PAGES
        for index in range(min(page_count, MAX_PDF_PAGES)):
            try:
                page_text = doc[index].get_text("text")
            except Exception as exc:
                raise CorruptedFileError(MSG_CORRUPTED) from exc
            parts.append(page_text)
            total += len(page_text)
            if total > MAX_STORED_CHARS * 2:  # plenty; stop before memory grows
                truncated = True
                break
    finally:
        doc.close()
    return finish("\n".join(parts), truncated)


# --- DOCX -------------------------------------------------------------------

def _extract_docx(path):
    try:
        from docx import Document
        from docx.oxml.ns import qn
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError:
        raise ParserUnavailableError(MSG_DOCX_UNAVAILABLE) from None

    try:
        # Open the file ourselves instead of passing the path. If python-docx
        # fails halfway on broken XML it leaves a file it opened itself open,
        # and Windows then refuses to delete the upload. With our own handle,
        # this `with` always closes it, so cleanup works on every system.
        with open(path, "rb") as handle:
            document = Document(handle)
        parts = []
        _add_headers(document, parts)
        # Walk the body in order so tables stay between the paragraphs around them.
        for child in document.element.body.iterchildren():
            if child.tag == qn("w:p"):
                parts.append(Paragraph(child, document).text)
            elif child.tag == qn("w:tbl"):
                _add_table(Table(child, document), parts, depth=1)
            if sum(len(p) for p in parts) > MAX_STORED_CHARS * 2:
                return finish("\n".join(parts), truncated=True)
    except ResumeParseError:
        raise
    except Exception as exc:  # bad XML, missing parts, odd package structure
        raise CorruptedFileError(MSG_CORRUPTED) from exc
    return finish("\n".join(parts))


def _add_headers(document, parts):
    seen = set()
    for section in document.sections:
        header = section.header
        if header.is_linked_to_previous:
            continue
        text = "\n".join(p.text for p in header.paragraphs).strip()
        if text and text not in seen:
            seen.add(text)
            parts.append(text)


def _add_table(table, parts, depth):
    """One line per row, cells separated by ' | '. Merged cells repeat in
    python-docx, so each underlying cell is used once."""
    for row in table.rows:
        seen_cells = set()
        texts = []
        for cell in row.cells:
            if id(cell._tc) in seen_cells:
                continue
            seen_cells.add(id(cell._tc))
            text = "\n".join(p.text for p in cell.paragraphs).strip()
            if text:
                texts.append(text)
            if depth < MAX_TABLE_DEPTH:
                for nested in cell.tables:
                    _add_table(nested, parts, depth + 1)
        if texts:
            parts.append(" | ".join(texts))
