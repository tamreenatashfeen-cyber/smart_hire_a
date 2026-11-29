"""Resume files for tests, generated on the fly (nothing binary is committed).

What each helper needs:
- DOCX files: python-docx.
- Valid / text-less PDFs: nothing (written by hand below).
- Encrypted PDF: pypdf.
- Actually *parsing* a PDF: PyMuPDF (tests that need it are skipped without it).
"""
import io
import zipfile
from importlib.util import find_spec

from app.utils.validators import OLE_SIGNATURE

HAVE_DOCX = find_spec("docx") is not None
HAVE_PYPDF = find_spec("pypdf") is not None
HAVE_PYMUPDF = find_spec("pymupdf") is not None or find_spec("fitz") is not None

RESUME_LINES = [
    "Sara Malik",
    "Junior Python developer with a final-year project built in Flask and SQLite.",
    "Skills: Python, Flask, SQL, Git, HTML, CSS",
    "Education: BS Computer Science, 2026",
]


def make_docx(paragraphs=None, table_rows=None, header=None):
    """A real .docx. `paragraphs` default to a short resume."""
    from docx import Document

    document = Document()
    if header:
        document.sections[0].header.paragraphs[0].text = header
    for text in paragraphs if paragraphs is not None else RESUME_LINES:
        document.add_paragraph(text)
    if table_rows:
        table = document.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for r, row in enumerate(table_rows):
            for c, value in enumerate(row):
                table.cell(r, c).text = value
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def make_docx_with_broken_xml():
    """Passes the ZIP and 'word/document.xml exists' checks but is not Word."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", "<<< this is not xml")
    return buffer.getvalue()


def make_zip_named_docx():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("notes.txt", "just a zip file")
    return buffer.getvalue()


def make_docx_zip_bomb(megabytes):
    """A valid-looking docx whose contents unpack to `megabytes` of zeros."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", "<w/>")
        archive.writestr("word/padding.bin", b"\0" * (megabytes * 1024 * 1024))
    return buffer.getvalue()


def _pdf_from_content(content):
    """Assemble a one-page PDF with a correct cross-reference table."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref_at = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref_at)
    return bytes(out)


def make_pdf(lines=None):
    """A valid text-based PDF."""
    lines = lines if lines is not None else RESUME_LINES
    ops = [b"BT /F1 12 Tf 14 TL 72 720 Td"]
    for line in lines:
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops.append(b"(" + escaped.encode("latin-1") + b") Tj T*")
    ops.append(b"ET")
    return _pdf_from_content(b"\n".join(ops))


def make_textless_pdf():
    """A valid PDF page with a drawn box and no text, like a scanned resume
    that has no text layer."""
    return _pdf_from_content(b"0.8 g 72 600 200 100 re f")


def make_encrypted_pdf():
    """A PDF protected with a password (needs pypdf)."""
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    for page in PdfReader(io.BytesIO(make_pdf())).pages:
        writer.add_page(page)
    writer.encrypt("secret-password")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def make_corrupted_pdf():
    return b"%PDF-1.4\n" + bytes(range(256)) * 4 + b"\nthis is not a pdf body"


EXE_BYTES = b"MZ\x90\x00\x03\x00\x00\x00" + b"\x00" * 200
TEXT_BYTES = b"This is just a text file pretending to be a resume.\n" * 3
OLD_DOC_BYTES = OLE_SIGNATURE + b"\x00" * 512
