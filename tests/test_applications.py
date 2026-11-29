"""Applying to a job, My Applications, protected resume download and the
schema migration (step 3). Success paths use real DOCX files; PDF parsing
itself is covered in test_uploads.py (it needs PyMuPDF)."""
import io
import os
import re
import sqlite3
import unittest
from pathlib import Path
from unittest import mock

from app import create_app
from app.repositories import applications as applications_repo
from app.services import application_service, resume_parser
from tests import fixtures as fx
from tests.test_jobs import JobTestCase, PASSWORD

MB = 1024 * 1024


@unittest.skipUnless(fx.HAVE_DOCX, "python-docx not installed")
class ApplicationTestCase(JobTestCase):
    def setUp(self):
        super().setUp()
        self.uploads = Path(self.app.config["UPLOAD_FOLDER"])
        self.job_id = self.add_job(self.rec_a, title="Python Dev", skills="Python, Flask")
        self.app_2 = self.make_user("Applicant Two", "two@example.com", "Applicant")
        self.client_2 = self.login_client("two@example.com")

    # -- helpers
    def files(self):
        return sorted(p.name for p in self.uploads.iterdir())

    def upload(self, client, job_id=None, filename="cv.docx", content=None, token=True, field="resume"):
        job_id = job_id or self.job_id
        data = {}
        if field:
            data[field] = (io.BytesIO(fx.make_docx() if content is None else content), filename)
        if self.csrf and token:
            data["csrf_token"] = self.page_token(client, f"/applicant/jobs/{job_id}")
        return client.post(f"/applicant/jobs/{job_id}/apply", data=data,
                           content_type="multipart/form-data")

    def apply(self, client=None, **kwargs):
        """Apply and expect success; returns the new application row."""
        client = client or self.client_app
        response = self.upload(client, **kwargs)
        self.assertEqual(response.status_code, 302, response.get_data(as_text=True)[:500])
        return self.row("SELECT * FROM applications ORDER BY application_id DESC LIMIT 1")

    def assert_nothing_saved(self):
        self.assertEqual(self.count("applications"), 0)
        self.assertEqual(self.files(), [])


# ---------------------------------------------------------------------------
class ApplyFormTests(ApplicationTestCase):
    def test_job_page_shows_the_form(self):
        page = self.client_app.get(f"/applicant/jobs/{self.job_id}").get_data(as_text=True)
        self.assertIn('enctype="multipart/form-data"', page)
        self.assertIn('name="csrf_token"', page)
        self.assertIn('accept=".pdf,.docx"', page)
        self.assertIn("PDF or DOCX, text-based, English, max 5 MB", page)
        self.assertIn('src="/static/js/apply.js"', page)
        self.assertNotIn("<script>", page.replace('<script src=', ""))  # no inline JS
        self.assertTrue((Path(self.app.static_folder) / "js" / "apply.js").is_file())

    def test_limit_in_the_page_comes_from_config(self):
        self.app.config["MAX_UPLOAD_MB"] = 3
        page = self.client_app.get(f"/applicant/jobs/{self.job_id}").get_data(as_text=True)
        self.assertIn("max 3 MB", page)
        self.assertIn(f'data-max-bytes="{3 * MB}"', page)
        self.assertNotIn(f'data-max-bytes="{5 * MB}"', page)

    def test_apply_route_checks_the_configured_limit(self):
        self.app.config["MAX_UPLOAD_MB"] = 1
        response = self.upload(self.client_app, content=b"%PDF-" + b"0" * MB, filename="cv.pdf")
        self.assertEqual(response.status_code, 400)
        self.assertIn("larger than 1 MB", self.text(response))

    def test_already_applied_notice_replaces_the_form(self):
        application = self.apply()
        page = self.client_app.get(f"/applicant/jobs/{self.job_id}").get_data(as_text=True)
        self.assertIn("You have already applied", page)
        self.assertIn(f'href="/applicant/applications/{application["application_id"]}"', page)
        self.assertNotIn('type="file"', page)
        self.assertNotIn("apply.js", page)

    def test_other_applicant_still_sees_the_form(self):
        self.apply()
        page = self.client_2.get(f"/applicant/jobs/{self.job_id}").get_data(as_text=True)
        self.assertIn('type="file"', page)


# ---------------------------------------------------------------------------
class ApplySuccessTests(ApplicationTestCase):
    def test_docx_application_is_stored(self):
        response = self.upload(self.client_app, filename="Sara Malik CV.docx")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/applicant/applications"))

        row = self.row("SELECT * FROM applications")
        self.assertEqual((row["job_id"], row["applicant_id"]), (self.job_id, self.app_1))
        self.assertEqual((row["status"], row["processing_status"]), ("pending", "queued"))
        self.assertEqual(row["resume_original_name"], "Sara_Malik_CV.docx")
        self.assertIn("Junior Python developer", row["resume_text"])
        self.assertIn("Skills: Python, Flask, SQL", row["resume_text"])

        # Stored under a generated name, directly inside UPLOAD_FOLDER, never under static.
        self.assertRegex(row["resume_path"], r"^[0-9a-f]{32}\.docx$")
        self.assertEqual(self.files(), [row["resume_path"]])
        stored = (self.uploads / row["resume_path"]).resolve()
        self.assertEqual(stored.parent, self.uploads.resolve())
        self.assertNotIn(Path(self.app.static_folder).resolve(), stored.parents)
        self.assertNotIn("static", stored.parts[len(self.uploads.resolve().parts):])
        self.assertEqual(stored.read_bytes()[:2], b"PK")  # the real upload, byte for byte

        page = self.text(self.client_app.get("/applicant/applications"))
        self.assertIn("Application submitted", page)

    def test_pdf_application_is_stored_as_pdf(self):
        # PDF parsing needs PyMuPDF, so the extractor is stubbed here; the
        # point is the storage name, extension and original name.
        result = resume_parser.ExtractionResult(text="Extracted text. " * 10, truncated=False)
        with mock.patch.object(resume_parser, "extract_text", return_value=result) as extractor:
            row = self.apply(filename="My Resume.PDF", content=fx.make_pdf())
        self.assertRegex(row["resume_path"], r"^[0-9a-f]{32}\.pdf$")
        self.assertEqual(row["resume_original_name"], "My_Resume.pdf")
        self.assertEqual(row["resume_text"], result.text)
        self.assertEqual(Path(extractor.call_args.args[0]).name, row["resume_path"])
        self.assertEqual(self.files(), [row["resume_path"]])

    def test_each_application_gets_its_own_file_name(self):
        first = self.apply(self.client_app)
        second = self.apply(self.client_2)
        self.assertNotEqual(first["resume_path"], second["resume_path"])
        self.assertEqual(len(self.files()), 2)

    def test_hostile_original_name_is_sanitised_and_escaped(self):
        row = self.apply(filename="../../<script>alert(1)</script> résumé.docx")
        name = row["resume_original_name"]
        self.assertRegex(name, r"^[A-Za-z0-9_.-]+\.docx$")
        self.assertNotIn("..", name)
        self.assertEqual(self.files(), [row["resume_path"]])  # nothing written outside the name
        page = self.client_app.get(f"/applicant/applications/{row['application_id']}").get_data(as_text=True)
        self.assertNotIn("<script>alert(1)", page)

    def test_uppercase_extension_is_accepted(self):
        row = self.apply(filename="CV.DOCX")
        self.assertEqual(row["resume_original_name"], "CV.docx")

    def test_very_long_resume_is_truncated_with_a_notice(self):
        content = fx.make_docx(paragraphs=["Experience line with some words. " * 3] * 30)
        with mock.patch.object(resume_parser, "MAX_STORED_CHARS", 300):
            response = self.upload(self.client_app, content=content)
        self.assertEqual(response.status_code, 302)
        row = self.row("SELECT resume_text FROM applications")
        self.assertLessEqual(len(row["resume_text"]), 300)
        self.assertIn("only the first part", self.text(self.client_app.get("/applicant/applications")))

    def test_nothing_is_started_in_the_background(self):
        # Step 4 owns analysis: the application just waits in the queue.
        row = self.apply()
        self.assertEqual(row["processing_status"], "queued")
        self.assertEqual(self.count("parsed_resumes") + self.count("match_results"), 0)


# ---------------------------------------------------------------------------
class ApplyRejectionTests(ApplicationTestCase):
    def assert_rejected(self, response, message):
        self.assertEqual(response.status_code, 400)  # every file problem is a 400
        page = self.text(response)
        self.assertIn(message, page)
        self.assertIn('id="resume-error"', page)
        self.assertIn("is-invalid", page)
        self.assertIn('aria-invalid="true"', page)
        self.assertIn('type="file"', page)  # the job page still works, form included
        self.assertIn(self.job_title(), page)
        self.assert_nothing_saved()

    def job_title(self):
        return "Python Dev"

    def test_no_file_field(self):
        self.assert_rejected(self.upload(self.client_app, field=None), "Choose a resume file to upload.")

    def test_no_file_selected(self):
        response = self.client_app.post(
            f"/applicant/jobs/{self.job_id}/apply",
            data={"resume": (io.BytesIO(b""), "")}, content_type="multipart/form-data")
        self.assert_rejected(response, "Choose a resume file to upload.")

    def test_empty_file(self):
        self.assert_rejected(self.upload(self.client_app, filename="cv.docx", content=b""),
                             "This file is empty.")
        self.assert_rejected(self.upload(self.client_app, filename="cv.pdf", content=b""),
                             "This file is empty.")

    def test_wrong_extensions(self):
        self.assert_rejected(self.upload(self.client_app, filename="cv.txt", content=fx.TEXT_BYTES),
                             "Upload a PDF or DOCX file.")
        self.assert_rejected(self.upload(self.client_app, filename="cv.exe", content=fx.EXE_BYTES),
                             "Upload a PDF or DOCX file.")

    def test_legacy_doc(self):
        self.assert_rejected(self.upload(self.client_app, filename="cv.doc", content=fx.OLD_DOC_BYTES),
                             "Old .doc files are not supported. Save as .docx or PDF.")

    def test_wrong_real_content(self):
        cases = [("cv.pdf", fx.TEXT_BYTES, "not a real PDF"),
                 ("cv.pdf", fx.EXE_BYTES, "not a real PDF"),          # a renamed .exe
                 ("cv.docx", fx.EXE_BYTES, "not a real Word"),
                 ("cv.docx", fx.make_zip_named_docx(), "not a real Word"),  # a renamed .zip
                 ("cv.docx", fx.make_pdf(), "not a real Word")]
        for filename, content, message in cases:
            with self.subTest(filename=filename, content=content[:4]):
                self.assert_rejected(self.upload(self.client_app, filename=filename, content=content), message)

    def test_content_type_header_is_not_trusted(self):
        response = self.client_app.post(
            f"/applicant/jobs/{self.job_id}/apply",
            data={"resume": (io.BytesIO(fx.EXE_BYTES), "cv.pdf", "application/pdf")},
            content_type="multipart/form-data")
        self.assert_rejected(response, "not a real PDF")

    def test_file_over_the_limit_but_under_the_request_limit(self):
        # 5 MB + 1 KB passes the 6 MB request cap, so the exact check must catch it.
        content = b"%PDF-" + b"0" * (5 * MB + 1024)
        self.assert_rejected(self.upload(self.client_app, filename="cv.pdf", content=content),
                             "larger than 5 MB")

    def test_file_exactly_at_the_limit_passes_validation(self):
        result = resume_parser.ExtractionResult(text="text " * 20, truncated=False)
        with mock.patch.object(resume_parser, "extract_text", return_value=result):
            response = self.upload(self.client_app, filename="cv.pdf", content=b"%PDF-" + b"0" * (5 * MB - 5))
        self.assertEqual(response.status_code, 302)

    def test_image_only_resume_has_no_readable_text(self):
        # A DOCX with almost no text stands in for a scan; the PDF equivalent
        # is covered in test_uploads.py.
        content = fx.make_docx(paragraphs=["Photo of my CV"])
        self.assert_rejected(self.upload(self.client_app, content=content), "couldn't find readable text")

    def test_corrupted_docx(self):
        self.assert_rejected(
            self.upload(self.client_app, content=fx.make_docx_with_broken_xml()), "may be damaged")

    def test_password_protected_pdf_message(self):
        error = resume_parser.EncryptedFileError(resume_parser.MSG_ENCRYPTED)
        with mock.patch.object(resume_parser, "extract_text", side_effect=error):
            self.assert_rejected(
                self.upload(self.client_app, filename="cv.pdf", content=fx.make_pdf()), "password-protected")

    def test_missing_parser_library_gives_a_clear_message(self):
        error = resume_parser.ParserUnavailableError(resume_parser.MSG_PDF_UNAVAILABLE)
        with mock.patch.object(resume_parser, "extract_text", side_effect=error):
            self.assert_rejected(
                self.upload(self.client_app, filename="cv.pdf", content=fx.make_pdf()), "not available on this server")

    def test_error_message_is_escaped(self):
        # Messages are fixed text, but the template must still escape them.
        error = resume_parser.CorruptedFileError("<script>alert(1)</script>")
        with mock.patch.object(resume_parser, "extract_text", side_effect=error):
            response = self.upload(self.client_app)
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("<script>alert(1)", response.get_data(as_text=True))


# ---------------------------------------------------------------------------
class ApplyFailureCleanupTests(ApplicationTestCase):
    def test_unexpected_database_failure_leaves_no_file_or_row(self):
        boom = sqlite3.OperationalError("disk I/O error")
        with mock.patch.object(applications_repo, "create_if_job_open", side_effect=boom):
            with self.assertLogs("app", level="ERROR"):
                response = self.upload(self.client_app)
        self.assertEqual(response.status_code, 500)
        self.assertIn("couldn't save your application", self.text(response))
        self.assertIn('type="file"', response.get_data(as_text=True))  # page still usable
        self.assert_nothing_saved()

    def test_unexpected_extractor_crash_leaves_no_file(self):
        with mock.patch.object(resume_parser, "extract_text", side_effect=MemoryError()):
            with self.assertLogs("app", level="ERROR"):
                response = self.upload(self.client_app)
        self.assertEqual(response.status_code, 500)
        self.assert_nothing_saved()

    def test_failure_while_saving_the_file_leaves_no_partial_file(self):
        with mock.patch("shutil.copyfileobj", side_effect=OSError("disk full")):
            with self.assertLogs("app", level="ERROR"):
                response = self.upload(self.client_app)
        self.assertEqual(response.status_code, 500)
        self.assert_nothing_saved()

    def test_job_closed_while_uploading_is_a_404_and_cleans_up(self):
        real_extract = resume_parser.extract_text

        def extract_then_close(path):
            result = real_extract(path)
            conn = self.db()
            conn.execute("UPDATE jobs SET status = 'closed' WHERE job_id = ?", (self.job_id,))
            conn.commit()
            conn.close()
            return result

        with mock.patch.object(resume_parser, "extract_text", side_effect=extract_then_close):
            response = self.upload(self.client_app)
        self.assertEqual(response.status_code, 404)
        self.assert_nothing_saved()

    def test_failed_attempt_can_be_retried(self):
        self.upload(self.client_app, content=fx.make_docx(paragraphs=["short"]))
        self.assert_nothing_saved()
        self.apply()
        self.assertEqual(self.count("applications"), 1)


class DuplicateApplicationTests(ApplicationTestCase):
    def test_second_application_is_blocked(self):
        first = self.apply()
        response = self.upload(self.client_app)
        self.assertEqual(response.status_code, 409)
        page = self.text(response)
        self.assertIn("You have already applied", page)
        self.assertIn(f"/applicant/applications/{first['application_id']}", page)
        self.assertEqual(self.count("applications"), 1)
        self.assertEqual(self.files(), [first["resume_path"]])  # no second file

    def test_duplicate_check_comes_after_file_validation(self):
        self.apply()
        response = self.upload(self.client_app, filename="cv.exe", content=fx.EXE_BYTES)
        self.assertEqual(response.status_code, 400)

    def test_race_between_check_and_insert(self):
        """Two submits at once: the duplicate check passes for both, the
        UNIQUE constraint stops the second, and its file is removed."""
        first = self.apply()
        real = applications_repo.get_for_applicant_job
        calls = []

        def blind_first_call(job_id, applicant_id):
            calls.append(1)
            return None if len(calls) == 1 else real(job_id, applicant_id)

        with mock.patch.object(applications_repo, "get_for_applicant_job", side_effect=blind_first_call):
            response = self.upload(self.client_app)

        self.assertGreaterEqual(len(calls), 2)  # the pre-check and the IntegrityError lookup
        self.assertEqual(response.status_code, 409)
        self.assertIn("You have already applied", self.text(response))
        self.assertEqual(self.count("applications"), 1)
        self.assertEqual(self.files(), [first["resume_path"]])

    def test_integrity_error_that_is_not_a_duplicate_is_not_hidden(self):
        error = sqlite3.IntegrityError("FOREIGN KEY constraint failed")
        with mock.patch.object(applications_repo, "create_if_job_open", side_effect=error):
            with self.assertLogs("app", level="ERROR"):
                response = self.upload(self.client_app)
        self.assertEqual(response.status_code, 500)
        self.assert_nothing_saved()

    def test_same_applicant_can_apply_to_different_jobs(self):
        other_job = self.add_job(self.rec_a, title="Other job")
        self.apply()
        self.apply(job_id=other_job)
        self.assertEqual(self.count("applications"), 2)


# ---------------------------------------------------------------------------
class ResolveResumeFileTests(unittest.TestCase):
    """The service-level path guard, tested directly (the download route has
    a second line of defence in send_from_directory)."""

    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "uploads"
        self.root.mkdir()
        (self.root / "ok.pdf").write_bytes(b"%PDF-")
        (Path(self._tmp.name) / "secret.txt").write_text("secret")
        (self.root / "folder").mkdir()

    def test_plain_file_inside_the_folder(self):
        self.assertEqual(application_service.resolve_resume_file(self.root, "ok.pdf"), (self.root / "ok.pdf").resolve())

    def test_everything_else_is_refused(self):
        outside = str(Path(self._tmp.name) / "secret.txt")
        for stored in ["../secret.txt", outside, "folder/../../secret.txt", "folder", ".", "", "missing.pdf",
                       "folder/ok.pdf", "bad\x00name.pdf"]:
            with self.subTest(stored=stored):
                self.assertIsNone(application_service.resolve_resume_file(self.root, stored))

    def test_symlink_to_a_file_outside(self):
        try:
            os.symlink(Path(self._tmp.name) / "secret.txt", self.root / "link.pdf")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not available here")
        self.assertIsNone(application_service.resolve_resume_file(self.root, "link.pdf"))


class ApplyAccessTests(ApplicationTestCase):
    def test_closed_job_rejects_applications(self):
        closed = self.add_job(self.rec_a, title="Closed", status="closed")
        response = self.upload(self.client_app, job_id=closed)
        self.assertEqual(response.status_code, 404)
        self.assert_nothing_saved()

    def test_missing_job(self):
        self.assertEqual(self.upload(self.client_app, job_id=9999).status_code, 404)
        self.assert_nothing_saved()

    def test_recruiter_cannot_apply(self):
        self.assertEqual(self.upload(self.client_a).status_code, 403)
        self.assertEqual(self.upload(self.client_b).status_code, 403)
        self.assert_nothing_saved()

    def test_logged_out_user_is_redirected_to_login(self):
        anon = self.app.test_client()
        response = self.upload(anon)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])
        self.assert_nothing_saved()

    def test_get_on_the_apply_url_is_not_allowed(self):
        self.assertEqual(self.client_app.get(f"/applicant/jobs/{self.job_id}/apply").status_code, 405)


class ApplyCsrfTests(ApplicationTestCase):
    csrf = True

    def test_post_without_token_is_rejected(self):
        response = self.upload(self.client_app, token=False)
        self.assertEqual(response.status_code, 400)
        self.assert_nothing_saved()

    def test_post_with_wrong_token_is_rejected(self):
        response = self.client_app.post(
            f"/applicant/jobs/{self.job_id}/apply",
            data={"resume": (io.BytesIO(fx.make_docx()), "cv.docx"), "csrf_token": "nope"},
            content_type="multipart/form-data")
        self.assertEqual(response.status_code, 400)
        self.assert_nothing_saved()

    def test_post_with_token_works(self):
        response = self.upload(self.client_app)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.count("applications"), 1)

    def test_form_carries_a_token(self):
        page = self.client_app.get(f"/applicant/jobs/{self.job_id}").get_data(as_text=True)
        self.assertRegex(page, r'<form id="apply-form"[^>]*>\s*<input type="hidden" name="csrf_token"')


class OversizedRequestTests(ApplicationTestCase):
    def test_real_oversized_post_gets_the_friendly_413_page(self):
        limit = self.app.config["MAX_CONTENT_LENGTH"]
        self.assertEqual(limit, 6 * MB)
        body = b"%PDF-" + b"0" * (limit + 1024)
        response = self.upload(self.client_app, filename="huge.pdf", content=body)
        self.assertEqual(response.status_code, 413)
        page = self.text(response)
        self.assertIn("File too large", page)
        self.assertIn("larger than 5 MB", page)
        self.assertIn("Choose a smaller file", page)
        self.assert_nothing_saved()

    def test_413_page_also_shown_when_csrf_is_on(self):
        self.app.config["CSRF_ENABLED"] = True  # harmless if the app ignores the key
        limit = self.app.config["MAX_CONTENT_LENGTH"]
        response = self.upload(self.client_app, filename="huge.pdf", content=b"%PDF-" + b"0" * (limit + 10))
        self.assertEqual(response.status_code, 413)


# ---------------------------------------------------------------------------
class MyApplicationsTests(ApplicationTestCase):
    def test_empty_state(self):
        page = self.text(self.client_app.get("/applicant/applications"))
        self.assertIn("You haven't applied to any jobs yet.", page)
        self.assertIn('href="/applicant/jobs"', page)

    def test_list_fields(self):
        row = self.apply()
        page = self.text(self.client_app.get("/applicant/applications"))
        self.assertIn("Python Dev", page)
        self.assertIn(f"/applicant/applications/{row['application_id']}", page)
        self.assertIn(f"/applicant/jobs/{self.job_id}", page)  # job still open: link to it
        self.assertRegex(page, r"\d{1,2} [A-Z][a-z]{2} \d{4}")
        self.assertIn("Pending", page)
        self.assertIn("Waiting for analysis", page)
        self.assertIn("<svg", page)  # status is never colour alone

    def test_only_own_applications_are_listed(self):
        other_job = self.add_job(self.rec_a, title="Other person's job")
        self.apply(self.client_app)
        self.apply(self.client_2, job_id=other_job)
        mine = self.client_app.get("/applicant/applications").get_data(as_text=True)
        theirs = self.client_2.get("/applicant/applications").get_data(as_text=True)
        self.assertIn("Python Dev", mine)
        self.assertNotIn("Other person&#39;s job", mine)
        self.assertIn("Other person&#39;s job", theirs)
        self.assertNotIn("Python Dev", theirs)

    def test_newest_first(self):
        second_job = self.add_job(self.rec_a, title="Second job")
        self.apply()
        self.apply(job_id=second_job)
        conn = self.db()
        conn.execute("UPDATE applications SET applied_at = '2026-01-01 10:00:00' WHERE job_id = ?", (self.job_id,))
        conn.execute("UPDATE applications SET applied_at = '2026-02-01 10:00:00' WHERE job_id = ?", (second_job,))
        conn.commit()
        conn.close()
        page = self.client_app.get("/applicant/applications").get_data(as_text=True)
        self.assertLess(page.index("Second job"), page.index("Python Dev"))

    def test_closed_job_is_listed_without_a_job_link(self):
        self.apply()
        conn = self.db()
        conn.execute("UPDATE jobs SET status = 'closed' WHERE job_id = ?", (self.job_id,))
        conn.commit()
        conn.close()
        page = self.client_app.get("/applicant/applications").get_data(as_text=True)
        self.assertIn("Python Dev", page)
        self.assertNotIn(f'href="/applicant/jobs/{self.job_id}"', page)

    def test_every_status_has_text_and_icon(self):
        labels = {"pending": "Pending", "shortlisted": "Shortlisted", "on_hold": "On Hold", "rejected": "Rejected"}
        for status, label in labels.items():
            job = self.add_job(self.rec_a, title=f"Job {status}")
            app_id = self.add_application(job, self.app_1)
            conn = self.db()
            conn.execute("UPDATE applications SET status = ? WHERE application_id = ?", (status, app_id))
            conn.commit()
            conn.close()
        page = self.client_app.get("/applicant/applications").get_data(as_text=True)
        for status, label in labels.items():
            with self.subTest(status=status):
                self.assertRegex(page, rf'(?s)badge-status-{status}[^>]*>\s*<svg[^>]*aria-hidden="true".*?</svg>{label}')

    def test_processing_labels(self):
        for status, label in [("queued", "Waiting for analysis"), ("processing", "Analysis in progress"),
                              ("done", "Analysis complete"), ("failed", "Analysis failed")]:
            with self.subTest(status=status):
                self.assertEqual(application_service.processing_label(status), label)

    def test_navbar_active_states(self):
        row = self.apply()
        active = r'class="nav-link active"[^>]*href="{}">{}'
        for url in ("/applicant/applications", f"/applicant/applications/{row['application_id']}"):
            page = self.client_app.get(url).get_data(as_text=True)
            self.assertRegex(page, active.format("/applicant/applications", "My Applications"))
            self.assertNotRegex(page, active.format("/applicant/jobs", "Browse Jobs"))
        for url in ("/applicant/jobs", f"/applicant/jobs/{self.job_id}"):
            page = self.client_2.get(url).get_data(as_text=True)
            self.assertRegex(page, active.format("/applicant/jobs", "Browse Jobs"))
            self.assertNotRegex(page, active.format("/applicant/applications", "My Applications"))

    def test_browse_jobs_stays_active_when_apply_fails(self):
        response = self.upload(self.client_app, filename="cv.exe", content=fx.EXE_BYTES)
        self.assertRegex(response.get_data(as_text=True), r'class="nav-link active"[^>]*href="/applicant/jobs">Browse Jobs')

    def test_roles_and_login(self):
        row = self.apply()
        urls = ["/applicant/applications", f"/applicant/applications/{row['application_id']}"]
        for url in urls:
            self.assertEqual(self.client_a.get(url).status_code, 403)  # recruiter
            response = self.app.test_client().get(url)
            self.assertEqual(response.status_code, 302)
            self.assertIn("/login", response.headers["Location"])


class ApplicationDetailTests(ApplicationTestCase):
    def test_detail_fields(self):
        row = self.apply(filename="Sara CV.docx")
        page = self.text(self.client_app.get(f"/applicant/applications/{row['application_id']}"))
        self.assertIn("Python Dev", page)
        self.assertIn("Sara_CV.docx", page)
        self.assertIn("Pending", page)
        self.assertIn("Waiting for analysis", page)
        self.assertIn(f"/resumes/{row['application_id']}/download", page)
        self.assertIn("Download resume", page)
        # Step 4: the temporary text preview is gone. A fresh application that has not been
        # analysed shows the "analysing" message and no score.
        self.assertIn("Analysing your resume. This can take up to 30 seconds.", page)
        self.assertNotIn("Extracted text preview", page)
        self.assertNotIn("Temporary", page)
        self.assertNotIn("<pre", page)
        self.assertNotIn("match score", page.lower())

    def test_resume_text_is_not_shown_on_the_page(self):
        # Step 4 removed the text preview: the stored text is never echoed into the page.
        content = fx.make_docx(paragraphs=["abcdefghij" * 10] * 30)  # 3000+ characters
        row = self.apply(content=content)
        self.assertGreater(len(self.row("SELECT resume_text FROM applications")["resume_text"]), 2000)
        page = self.text(self.client_app.get(f"/applicant/applications/{row['application_id']}"))
        self.assertNotIn("abcdefghij", page)
        self.assertNotIn("preview shortened", page)

    def test_resume_text_is_never_put_into_the_page(self):
        # The old test checked that the preview was escaped. With no preview, a hostile resume
        # must not appear in the page at all (escaping of AI text is tested in tests/test_ai.py).
        content = fx.make_docx(paragraphs=["<script>alert(1)</script> and <b>bold</b> skills in Python, Flask and SQL."])
        row = self.apply(content=content)
        page = self.client_app.get(f"/applicant/applications/{row['application_id']}").get_data(as_text=True)
        self.assertNotIn("<script>alert(1)", page)
        self.assertNotIn("<b>bold</b>", page)
        self.assertNotIn("&lt;script&gt;", page)

    def test_other_applicants_application_is_404(self):
        row = self.apply(self.client_app)
        self.assertEqual(self.client_2.get(f"/applicant/applications/{row['application_id']}").status_code, 404)

    def test_missing_application_is_404(self):
        self.assertEqual(self.client_app.get("/applicant/applications/9999").status_code, 404)

    def test_other_and_missing_look_identical(self):
        row = self.apply(self.client_app)
        other = self.client_2.get(f"/applicant/applications/{row['application_id']}")
        missing = self.client_2.get("/applicant/applications/9999")
        self.assertEqual(other.get_data(), missing.get_data())

    def test_odd_rows_do_not_crash(self):
        # A row from before step 3: no original name, no text, no file.
        app_id = self.add_application(self.job_id, self.app_1, "old.pdf")
        response = self.client_app.get(f"/applicant/applications/{app_id}")
        self.assertEqual(response.status_code, 200)
        page = self.text(response)
        self.assertIn("resume.pdf", page)
        self.assertIn("Analysing your resume", page)  # fresh and queued, so it is still "in progress"
        self.assertEqual(self.client_app.get("/applicant/applications").status_code, 200)

    def test_row_whose_job_is_missing_does_not_crash(self):
        app_id = self.add_application(self.job_id, self.app_1, "x.pdf")
        conn = self.db()
        conn.execute("PRAGMA foreign_keys = OFF")  # impossible normally (cascade); simulate bad data
        conn.execute("DELETE FROM jobs WHERE job_id = ?", (self.job_id,))
        conn.commit()
        conn.close()
        self.assertEqual(self.client_app.get(f"/applicant/applications/{app_id}").status_code, 200)
        page = self.text(self.client_app.get("/applicant/applications"))
        self.assertIn("Job no longer available", page)


# ---------------------------------------------------------------------------
class DownloadTests(ApplicationTestCase):
    def setUp(self):
        super().setUp()
        self.application = self.apply(self.client_app, filename="Sara CV.docx")
        self.url = f"/resumes/{self.application['application_id']}/download"
        self.stored = self.uploads / self.application["resume_path"]

    def hostile_application(self, stored_name, applicant=None):
        job = self.add_job(self.rec_a, title=f"Hostile {stored_name}"[:100])
        return self.add_application(job, applicant or self.app_2, stored_name)

    def test_applicant_can_download_own_resume(self):
        response = self.client_app.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, self.stored.read_bytes())
        disposition = response.headers["Content-Disposition"]
        self.assertTrue(disposition.startswith("attachment"))
        self.assertIn("Sara_CV.docx", disposition)
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("no-store", response.headers["Cache-Control"])

    def test_owning_recruiter_can_download(self):
        response = self.client_a.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, self.stored.read_bytes())
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_other_recruiter_gets_404(self):
        self.assertEqual(self.client_b.get(self.url).status_code, 404)

    def test_other_applicant_gets_404(self):
        self.assertEqual(self.client_2.get(self.url).status_code, 404)

    def test_missing_application_gets_404(self):
        self.assertEqual(self.client_app.get("/resumes/9999/download").status_code, 404)
        self.assertEqual(self.client_a.get("/resumes/9999/download").status_code, 404)

    def test_forbidden_and_missing_look_identical(self):
        self.assertEqual(self.client_b.get(self.url).get_data(), self.client_b.get("/resumes/9999/download").get_data())

    def test_logged_out_user_is_redirected_to_login(self):
        response = self.app.test_client().get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_hostile_stored_paths_are_never_served(self):
        secret = Path(self.tmp) / "secret.txt"
        secret.write_text("TOP-SECRET-CONTENT")
        for stored in ["../secret.txt", "../../etc/passwd", "/etc/passwd", str(secret),
                       "sub/../../secret.txt", "..\\secret.txt", "%2e%2e/secret.txt", ".", "..", ""]:
            with self.subTest(stored=stored):
                app_id = self.hostile_application(stored, applicant=self.make_user(
                    f"H{abs(hash(stored)) % 10**6}", f"h{abs(hash(stored)) % 10**6}@example.com", "Applicant"))
                for client in (self.client_a,):  # the owning recruiter is allowed in, the path is not
                    response = client.get(f"/resumes/{app_id}/download")
                    self.assertEqual(response.status_code, 404)
                    self.assertNotIn(b"TOP-SECRET-CONTENT", response.data)
                    self.assertNotIn(b"root:", response.data)

    def test_symlink_pointing_outside_is_not_served(self):
        secret = Path(self.tmp) / "linked-secret.txt"
        secret.write_text("TOP-SECRET-CONTENT")
        link = self.uploads / "link.docx"
        try:
            os.symlink(secret, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not available here")
        app_id = self.hostile_application("link.docx")
        response = self.client_a.get(f"/resumes/{app_id}/download")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn(b"TOP-SECRET-CONTENT", response.data)

    def test_missing_file_on_disk_is_a_clean_404(self):
        self.stored.unlink()
        for client in (self.client_app, self.client_a):
            response = client.get(self.url)
            self.assertEqual(response.status_code, 404)
            self.assertIn("Page not found", response.get_data(as_text=True))

    def test_hostile_original_name_cannot_break_the_header(self):
        conn = self.db()
        conn.execute("UPDATE applications SET resume_original_name = ? WHERE application_id = ?",
                     ('../../evil"\r\nSet-Cookie: x=1<script>.docx', self.application["application_id"]))
        conn.commit()
        conn.close()
        response = self.client_app.get(self.url)
        self.assertEqual(response.status_code, 200)
        disposition = response.headers["Content-Disposition"]
        self.assertNotIn("\n", disposition)
        # The only cookie is the normal session cookie, nothing injected through the name.
        self.assertTrue(all(c.startswith("session=") for c in response.headers.getlist("Set-Cookie")))
        self.assertNotIn("<", disposition)
        self.assertNotIn("..", disposition)

    def test_old_row_without_original_name_downloads_with_a_generic_name(self):
        app_id = self.hostile_application("legacy.docx")
        (self.uploads / "legacy.docx").write_bytes(b"PK legacy")
        response = self.client_a.get(f"/resumes/{app_id}/download")
        self.assertEqual(response.status_code, 200)
        self.assertIn("resume.docx", response.headers["Content-Disposition"])

    def test_recruiter_blueprint_rules_are_unchanged(self):
        # The download route is outside the recruiter blueprint; its own guard
        # must not have loosened the recruiter or applicant areas.
        self.assertEqual(self.client_app.get("/recruiter/jobs").status_code, 403)
        self.assertEqual(self.client_a.get("/applicant/applications").status_code, 403)


# ---------------------------------------------------------------------------
class JobDeletionWithRealUploadsTests(ApplicationTestCase):
    def test_deleting_a_job_removes_files_saved_through_the_apply_flow(self):
        first = self.apply(self.client_app)
        second = self.apply(self.client_2)
        other_job = self.add_job(self.rec_a, title="Other job")
        keep = self.apply(self.client_app, job_id=other_job)
        outside = Path(self.tmp) / "outside.txt"
        outside.write_text("not a resume")
        self.assertEqual(len(self.files()), 3)

        response = self.post(self.client_a, f"/recruiter/jobs/{self.job_id}/delete")

        self.assertEqual(response.status_code, 302)
        self.assertIsNone(self.job(self.job_id))
        self.assertEqual(self.files(), [keep["resume_path"]])
        self.assertFalse((self.uploads / first["resume_path"]).exists())
        self.assertFalse((self.uploads / second["resume_path"]).exists())
        self.assertEqual(self.count("applications"), 1)
        self.assertTrue(outside.exists())

    def test_deleted_job_application_pages_are_gone(self):
        row = self.apply()
        self.post(self.client_a, f"/recruiter/jobs/{self.job_id}/delete")
        self.assertEqual(self.client_app.get(f"/applicant/applications/{row['application_id']}").status_code, 404)
        self.assertEqual(self.client_app.get(f"/resumes/{row['application_id']}/download").status_code, 404)

    def test_recruiter_delete_page_counts_real_applications(self):
        self.apply(self.client_app)
        self.apply(self.client_2)
        page = self.text(self.client_a.get(f"/recruiter/jobs/{self.job_id}/delete"))
        self.assertIn("2 applications", page)


# ---------------------------------------------------------------------------
class MigrationTests(unittest.TestCase):
    """A database made by step 1 or 2 has no resume_original_name column."""

    SCHEMA = Path(__file__).resolve().parent.parent / "schema.sql"

    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = os.path.join(self._tmp.name, "old.db")
        old_schema = re.sub(r"^\s*resume_original_name[^\n]*\n", "", self.SCHEMA.read_text(encoding="utf-8"), flags=re.M)
        self.assertNotIn("resume_original_name TEXT,", old_schema)  # the "old" schema really lacks it
        conn = sqlite3.connect(self.db_path)
        conn.executescript(old_schema)
        conn.execute("INSERT INTO users (full_name, email, password_hash, role) VALUES ('R', 'r@example.com', 'x', 'Recruiter')")
        conn.execute("INSERT INTO users (full_name, email, password_hash, role) VALUES ('A', 'a@example.com', 'x', 'Applicant')")
        conn.execute("INSERT INTO jobs (recruiter_id, title, description, required_skills) VALUES (1, 'Old job', 'An old job description here.', 'Python')")
        conn.execute("INSERT INTO applications (job_id, applicant_id, resume_path, resume_text) VALUES (1, 2, 'old.pdf', 'old text')")
        conn.commit()
        conn.close()

    def columns(self):
        conn = sqlite3.connect(self.db_path)
        try:
            return [row[1] for row in conn.execute("PRAGMA table_info(applications)")]
        finally:
            conn.close()

    def make_app(self):
        return create_app("testing", {"DATABASE": self.db_path, "CSRF_ENABLED": False,
                                      "UPLOAD_FOLDER": os.path.join(self._tmp.name, "up")})

    def test_precondition_old_database_lacks_the_column(self):
        self.assertNotIn("resume_original_name", self.columns())

    def test_starting_the_app_adds_the_column_and_keeps_data(self):
        self.make_app()
        self.assertIn("resume_original_name", self.columns())
        conn = sqlite3.connect(self.db_path)
        row = conn.execute("SELECT resume_path, resume_text, resume_original_name, status, processing_status "
                           "FROM applications").fetchone()
        conn.close()
        self.assertEqual(row, ("old.pdf", "old text", None, "pending", "queued"))

    def test_migration_is_idempotent(self):
        self.make_app()
        self.make_app()  # second start must not fail with "duplicate column name"
        self.make_app()
        self.assertEqual(self.columns().count("resume_original_name"), 1)

    def test_fresh_database_has_the_column_too(self):
        fresh = os.path.join(self._tmp.name, "fresh.db")
        create_app("testing", {"DATABASE": fresh, "UPLOAD_FOLDER": os.path.join(self._tmp.name, "up2")})
        conn = sqlite3.connect(fresh)
        names = [row[1] for row in conn.execute("PRAGMA table_info(applications)")]
        conn.close()
        self.assertEqual(names.count("resume_original_name"), 1)

    @unittest.skipUnless(fx.HAVE_DOCX, "python-docx not installed")
    def test_old_row_works_in_the_app_and_new_applications_can_be_added(self):
        app = self.make_app()
        client = app.test_client()
        # Users in the old DB were inserted with a dummy hash, so give them a real one.
        from werkzeug.security import generate_password_hash
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE users SET password_hash = ?", (generate_password_hash(PASSWORD),))
        conn.commit()
        conn.close()
        client.post("/login", data={"email": "a@example.com", "password": PASSWORD})
        self.assertEqual(client.get("/applicant/applications/1").status_code, 200)
        # No original name was stored before step 3, so a generic one is shown.
        self.assertIn("resume.pdf", client.get("/applicant/applications/1").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
