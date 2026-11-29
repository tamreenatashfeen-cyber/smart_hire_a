"""Upload validation, name sanitising and text extraction (no web requests)."""
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services import resume_parser as rp
from app.utils import validators as v
from tests import fixtures as fx

MAX = 5 * 1024 * 1024


def check(filename, content, max_bytes=MAX):
    return v.validate_resume_upload(filename, io.BytesIO(content), max_bytes)


def message_for(filename, content, max_bytes=MAX):
    with unittest.TestCase().assertRaises(v.UploadError) as caught:
        check(filename, content, max_bytes)
    return caught.exception.message


class RejectionMessageTests(unittest.TestCase):
    def test_no_file(self):
        for filename, stream in [(None, None), ("", io.BytesIO(b"x")), ("   ", io.BytesIO(b"x")),
                                 ("cv.pdf", None)]:
            with self.subTest(filename=filename):
                with self.assertRaises(v.UploadError) as caught:
                    v.validate_resume_upload(filename, stream, MAX)
                self.assertEqual(caught.exception.message, v.MSG_NO_FILE)

    def test_empty_file(self):
        self.assertEqual(message_for("cv.pdf", b""), v.MSG_EMPTY)
        self.assertEqual(message_for("cv.docx", b""), v.MSG_EMPTY)

    def test_legacy_doc_has_its_own_message(self):
        self.assertEqual(message_for("cv.doc", fx.OLD_DOC_BYTES),
                         "Old .doc files are not supported. Save as .docx or PDF.")
        self.assertEqual(message_for("CV.DOC", fx.OLD_DOC_BYTES), v.MSG_OLD_DOC)

    def test_other_extensions(self):
        for name in ["cv.txt", "cv.exe", "cv", "cv.pdf.exe", "cv.docx.zip", "cv.rtf", ".pdf.", "cv.pdf "]:
            with self.subTest(name=name):
                self.assertEqual(message_for(name, b"%PDF-1.4 data"), v.MSG_BAD_EXTENSION)

    def test_content_must_match_the_extension(self):
        self.assertEqual(message_for("cv.pdf", fx.TEXT_BYTES), v.MSG_NOT_PDF)
        self.assertEqual(message_for("cv.pdf", fx.EXE_BYTES), v.MSG_NOT_PDF)
        self.assertEqual(message_for("cv.pdf", fx.make_zip_named_docx()), v.MSG_NOT_PDF)
        self.assertEqual(message_for("cv.docx", fx.TEXT_BYTES), v.MSG_NOT_DOCX)
        self.assertEqual(message_for("cv.docx", fx.EXE_BYTES), v.MSG_NOT_DOCX)
        self.assertEqual(message_for("cv.docx", fx.make_pdf()), v.MSG_NOT_DOCX)
        self.assertEqual(message_for("cv.docx", fx.make_zip_named_docx()), v.MSG_NOT_DOCX)  # a .zip

    def test_password_protected_or_old_office_file_named_docx(self):
        self.assertEqual(message_for("cv.docx", fx.OLD_DOC_BYTES), v.MSG_DOCX_PROTECTED)

    def test_truncated_zip_is_rejected(self):
        self.assertEqual(message_for("cv.docx", b"PK\x03\x04" + b"\x00" * 30), v.MSG_NOT_DOCX)

    def test_size_limit_is_exact(self):
        at_limit = b"%PDF-" + b"0" * (MAX - 5)
        self.assertEqual(check("cv.pdf", at_limit), ".pdf")
        message = message_for("cv.pdf", at_limit + b"0")
        self.assertEqual(message, "This file is larger than 5 MB. Choose a smaller file.")

    def test_size_limit_comes_from_the_argument(self):
        self.assertEqual(message_for("cv.pdf", b"%PDF-" + b"0" * 2000, 1024), v.msg_too_large(1024))
        self.assertIn("2 MB", v.msg_too_large(2 * 1024 * 1024))
        self.assertIn("1 MB", message_for("cv.pdf", b"%PDF-" + b"0" * (1024 * 1024), 1024 * 1024))

    @unittest.skipUnless(fx.HAVE_DOCX, "python-docx not installed")
    def test_zip_bomb_guards(self):
        bomb = fx.make_docx_zip_bomb(3)  # about 3 KB on disk, 3 MB unpacked
        with mock.patch.object(v, "DOCX_MAX_UNCOMPRESSED_BYTES", 1024 * 1024):
            self.assertEqual(message_for("cv.docx", bomb), v.MSG_DOCX_TOO_BIG)
        with mock.patch.object(v, "DOCX_MAX_ENTRIES", 1):
            self.assertEqual(message_for("cv.docx", fx.make_docx()), v.MSG_DOCX_TOO_BIG)
        # Under the real limits the same small bomb is accepted by this check
        # (its size is bounded by the upload limit and the unpacked cap).
        self.assertEqual(check("cv.docx", bomb), ".docx")

    def test_nothing_is_extracted_to_disk(self):
        before = set(Path(tempfile.gettempdir()).iterdir())
        with mock.patch.object(v, "DOCX_MAX_ENTRIES", 1):
            message_for("cv.docx", fx.make_zip_named_docx() * 1)
        self.assertEqual(set(Path(tempfile.gettempdir()).iterdir()) - before, set())


class AcceptedUploadTests(unittest.TestCase):
    def test_valid_pdf_and_stream_is_rewound(self):
        stream = io.BytesIO(fx.make_pdf())
        self.assertEqual(v.validate_resume_upload("My CV.PDF", stream, MAX), ".pdf")
        self.assertEqual(stream.tell(), 0)

    @unittest.skipUnless(fx.HAVE_DOCX, "python-docx not installed")
    def test_valid_docx_and_stream_is_rewound(self):
        stream = io.BytesIO(fx.make_docx())
        self.assertEqual(v.validate_resume_upload("cv.DOCX", stream, MAX), ".docx")
        self.assertEqual(stream.tell(), 0)

    def test_extension_taken_from_last_path_part(self):
        self.assertEqual(check("C:\\Users\\sara\\cv.pdf", fx.make_pdf()), ".pdf")
        self.assertEqual(check("../../cv.pdf", fx.make_pdf()), ".pdf")


class SanitizeNameTests(unittest.TestCase):
    def test_plain_names_are_kept(self):
        self.assertEqual(v.sanitize_original_name("sara_malik_resume.pdf", ".pdf"), "sara_malik_resume.pdf")
        self.assertEqual(v.sanitize_original_name("CV.PDF", ".pdf"), "CV.pdf")

    def test_paths_and_special_characters_are_removed(self):
        for raw in ["../../etc/passwd.pdf", "C:\\Users\\x\\my cv (final).pdf", "<script>alert(1)</script>.pdf",
                    "cv\r\nSet-Cookie: x=1.pdf", "na\x00me.pdf", "résumé 2026.pdf"]:
            with self.subTest(raw=raw):
                name = v.sanitize_original_name(raw, ".pdf")
                self.assertRegex(name, r"^[A-Za-z0-9_.-]+\.pdf$")
                self.assertNotIn("..", name)
                self.assertFalse(name.startswith("."))

    def test_empty_results_fall_back(self):
        for raw in ["", ".pdf", "..pdf", "***.pdf", "   .pdf", "../.pdf", "日本語.pdf"]:
            with self.subTest(raw=raw):
                self.assertEqual(v.sanitize_original_name(raw, ".pdf"), "resume.pdf")
        self.assertEqual(v.sanitize_original_name(".docx", ".docx"), "resume.docx")
        self.assertEqual(v.sanitize_original_name(None, ".docx"), "resume.docx")

    def test_length_is_capped(self):
        name = v.sanitize_original_name("a" * 500 + ".docx", ".docx")
        self.assertEqual(len(name), v.MAX_ORIGINAL_NAME_STEM + len(".docx"))

    def test_always_ends_with_the_validated_extension(self):
        # The claimed extension is replaced by the validated one, never kept.
        self.assertTrue(v.sanitize_original_name("cv.pdf.exe", ".pdf").endswith(".pdf"))
        self.assertFalse(v.sanitize_original_name("cv.pdf.exe", ".pdf").endswith(".exe"))


# ---------------------------------------------------------------------------
class CleanTextTests(unittest.TestCase):
    def test_removes_nul_and_control_characters(self):
        raw = "Skills\x00: Py\x07thon\x1b, SQL\x7f\x9f and\u200b Git\ufeff"
        self.assertEqual(rp.clean_text(raw), "Skills: Python, SQL and Git")

    def test_normalises_whitespace_but_keeps_line_breaks(self):
        raw = "  Name  \t Surname \r\n\r\n\r\n\r\nSkills:\xa0\xa0Python \x0c Flask\r"
        self.assertEqual(rp.clean_text(raw), "Name Surname\n\nSkills: Python\nFlask")

    def test_blank_lines_collapse_to_one(self):
        self.assertEqual(rp.clean_text("a\n\n\n\n\nb"), "a\n\nb")

    def test_empty_inputs(self):
        self.assertEqual(rp.clean_text(None), "")
        self.assertEqual(rp.clean_text(" \x00 \n\t"), "")

    def test_keeps_normal_unicode(self):
        self.assertEqual(rp.clean_text("Café — 日本語 – C++"), "Café — 日本語 – C++")


class FinishTests(unittest.TestCase):
    def test_threshold_for_no_readable_text(self):
        at_limit = "x" * rp.MIN_TEXT_CHARS
        self.assertEqual(rp.finish(at_limit).text, at_limit)
        with self.assertRaises(rp.NoReadableTextError) as caught:
            rp.finish("x" * (rp.MIN_TEXT_CHARS - 1))
        self.assertEqual(caught.exception.message, rp.MSG_NO_TEXT)
        self.assertIn("text-based", rp.MSG_NO_TEXT)

    def test_threshold_applies_after_cleaning(self):
        padded = "x" * 20 + "\x00 \n \t" * 50 + "y" * 20  # 40 real characters
        with self.assertRaises(rp.NoReadableTextError):
            rp.finish(padded)

    def test_long_text_is_truncated_and_flagged(self):
        with mock.patch.object(rp, "MAX_STORED_CHARS", 100):
            result = rp.finish("word " * 100)
        self.assertTrue(result.truncated)
        self.assertLessEqual(len(result.text), 100)

    def test_short_text_is_not_flagged(self):
        result = rp.finish("word " * 20)
        self.assertFalse(result.truncated)

    def test_exactly_at_the_limit_is_not_truncated(self):
        with mock.patch.object(rp, "MAX_STORED_CHARS", 100):
            result = rp.finish("x" * 100)
        self.assertFalse(result.truncated)
        self.assertEqual(len(result.text), 100)


# ---------------------------------------------------------------------------
class TempFileCase(unittest.TestCase):
    def write(self, name, content):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / name
        path.write_bytes(content)
        return path


@unittest.skipUnless(fx.HAVE_DOCX, "python-docx not installed")
class DocxExtractionTests(TempFileCase):
    def test_paragraphs_tables_and_headers(self):
        path = self.write("cv.docx", fx.make_docx(
            paragraphs=["Intro paragraph that is long enough to count as resume text."],
            table_rows=[["Python", "Expert"], ["SQL", "Good"]],
            header="Sara Malik | sara@example.com"))
        result = rp.extract_text(path)
        self.assertFalse(result.truncated)
        self.assertIn("Sara Malik | sara@example.com", result.text)
        self.assertIn("Intro paragraph", result.text)
        self.assertIn("Python | Expert", result.text)
        self.assertIn("SQL | Good", result.text)
        self.assertLess(result.text.index("Intro paragraph"), result.text.index("Python | Expert"))

    def test_short_document_has_no_readable_text(self):
        with self.assertRaises(rp.NoReadableTextError):
            rp.extract_text(self.write("cv.docx", fx.make_docx(paragraphs=["Too short"])))

    def test_broken_xml_is_corrupted(self):
        with self.assertRaises(rp.CorruptedFileError) as caught:
            rp.extract_text(self.write("cv.docx", fx.make_docx_with_broken_xml()))
        self.assertEqual(caught.exception.message, rp.MSG_CORRUPTED)

    def test_not_a_zip_is_corrupted(self):
        with self.assertRaises(rp.CorruptedFileError):
            rp.extract_text(self.write("cv.docx", fx.TEXT_BYTES))

    def test_very_long_document_is_truncated_and_flagged(self):
        with mock.patch.object(rp, "MAX_STORED_CHARS", 200):
            result = rp.extract_text(self.write("cv.docx", fx.make_docx(paragraphs=["word " * 40] * 20)))
        self.assertTrue(result.truncated)
        self.assertLessEqual(len(result.text), 200)

    def test_missing_library_gives_a_clear_error(self):
        path = self.write("cv.docx", fx.make_docx())
        with mock.patch.dict(sys.modules, {"docx": None}):
            with self.assertRaises(rp.ParserUnavailableError) as caught:
                rp.extract_text(path)
        self.assertIn("DOCX", caught.exception.message)


class FakeDoc:
    """Stands in for a PyMuPDF document so the PDF logic can be checked
    without the library (see FakePyMuPDFTests)."""

    def __init__(self, pages, needs_pass=False):
        self.pages = pages
        self.needs_pass = needs_pass
        self.closed = False
        self.page_count = len(pages)

    def __getitem__(self, index):
        text = self.pages[index]
        if isinstance(text, Exception):
            raise text
        return mock.Mock(get_text=mock.Mock(return_value=text))

    def close(self):
        self.closed = True


def fake_pymupdf(doc=None, open_error=None):
    module = mock.Mock()
    if open_error:
        module.open.side_effect = open_error
    else:
        module.open.return_value = doc
    return module


class FakePyMuPDFTests(TempFileCase):
    """These check *my* PDF code against the PyMuPDF API shape (open,
    needs_pass, page_count, doc[i].get_text, close). They do not prove how
    the real library behaves; the real-library tests below do, when it is
    installed."""

    def extract(self, module):
        path = self.write("cv.pdf", b"%PDF-1.4 fake")
        with mock.patch.dict(sys.modules, {"pymupdf": module}):
            return rp.extract_text(path)

    def test_reads_all_pages_and_closes_the_document(self):
        doc = FakeDoc(["Page one text. " * 5, "Page two text. " * 5])
        result = self.extract(fake_pymupdf(doc))
        self.assertIn("Page one text.", result.text)
        self.assertIn("Page two text.", result.text)
        self.assertFalse(result.truncated)
        self.assertTrue(doc.closed)

    def test_password_protected(self):
        doc = FakeDoc(["x" * 100], needs_pass=True)
        with self.assertRaises(rp.EncryptedFileError) as caught:
            self.extract(fake_pymupdf(doc))
        self.assertEqual(caught.exception.message, rp.MSG_ENCRYPTED)
        self.assertTrue(doc.closed)

    def test_open_failure_is_corrupted(self):
        with self.assertRaises(rp.CorruptedFileError) as caught:
            self.extract(fake_pymupdf(open_error=RuntimeError("cannot open broken document")))
        self.assertEqual(caught.exception.message, rp.MSG_CORRUPTED)

    def test_page_failure_is_corrupted_and_closes(self):
        doc = FakeDoc(["ok " * 30, RuntimeError("bad page")])
        with self.assertRaises(rp.CorruptedFileError):
            self.extract(fake_pymupdf(doc))
        self.assertTrue(doc.closed)

    def test_zero_pages_is_corrupted(self):
        with self.assertRaises(rp.CorruptedFileError):
            self.extract(fake_pymupdf(FakeDoc([])))

    def test_image_only_pdf_has_no_readable_text(self):
        with self.assertRaises(rp.NoReadableTextError):
            self.extract(fake_pymupdf(FakeDoc(["", "  \n", ""])))

    def test_page_limit_stops_reading_and_flags_it(self):
        doc = FakeDoc(["Page text goes here. " * 5] * 10)
        with mock.patch.object(rp, "MAX_PDF_PAGES", 3):
            result = self.extract(fake_pymupdf(doc))
        self.assertTrue(result.truncated)
        self.assertEqual(result.text.count("Page text goes here."), 3 * 5)

    def test_missing_library_gives_a_clear_error(self):
        path = self.write("cv.pdf", b"%PDF-1.4 fake")
        with mock.patch.dict(sys.modules, {"pymupdf": None, "fitz": None}):
            with self.assertRaises(rp.ParserUnavailableError) as caught:
                rp.extract_text(path)
        self.assertIn("PDF", caught.exception.message)

    def test_unknown_extension_is_rejected(self):
        with self.assertRaises(rp.CorruptedFileError):
            rp.extract_text(self.write("cv.txt", b"text"))


@unittest.skipUnless(fx.HAVE_PYMUPDF, "PyMuPDF not installed (pip install -r requirements.txt)")
class RealPdfExtractionTests(TempFileCase):
    def test_text_pdf(self):
        result = rp.extract_text(self.write("cv.pdf", fx.make_pdf()))
        self.assertIn("Junior Python developer", result.text)
        self.assertFalse(result.truncated)

    def test_image_only_pdf(self):
        with self.assertRaises(rp.NoReadableTextError):
            rp.extract_text(self.write("cv.pdf", fx.make_textless_pdf()))

    @unittest.skipUnless(fx.HAVE_PYPDF, "pypdf needed to build an encrypted PDF")
    def test_encrypted_pdf(self):
        with self.assertRaises(rp.EncryptedFileError):
            rp.extract_text(self.write("cv.pdf", fx.make_encrypted_pdf()))

    def test_corrupted_pdf(self):
        with self.assertRaises((rp.CorruptedFileError, rp.NoReadableTextError)):
            rp.extract_text(self.write("cv.pdf", fx.make_corrupted_pdf()))


if __name__ == "__main__":
    unittest.main()
