"""Job posting (recruiter) and job browsing (applicant): routes, ownership,
state rules, delete cascade, search and escaping."""
import html
import logging
import os
import re
from pathlib import Path
from unittest import mock

from werkzeug.security import generate_password_hash

from app import db
from app.repositories import users
from tests.base import AppTestCase

PASSWORD = "password123"
_PW_HASH = generate_password_hash(PASSWORD)

VALID = {
    "title": "Junior Python Developer",
    "description": "Build and maintain Flask features for our team.",
    "required_skills": "Python, Flask, SQL",
    "min_experience": "1",
}
XSS = "<script>alert(1)</script>"
XSS_ESCAPED = "&lt;script&gt;alert(1)&lt;/script&gt;"


class JobTestCase(AppTestCase):
    """Helpers: users and jobs are inserted directly, then each test drives
    the app through logged-in test clients."""

    def setUp(self):
        super().setUp()
        self.rec_a = self.make_user("Recruiter A", "a@example.com", "Recruiter")
        self.rec_b = self.make_user("Recruiter B", "b@example.com", "Recruiter")
        self.app_1 = self.make_user("Applicant One", "one@example.com", "Applicant")
        self.client_a = self.login_client("a@example.com")
        self.client_b = self.login_client("b@example.com")
        self.client_app = self.login_client("one@example.com")

    # -- setup helpers
    def make_user(self, name, email, role):
        with self.app.app_context():
            return users.create(name, email, _PW_HASH, role)

    def login_client(self, email):
        client = self.app.test_client()
        data = {"email": email, "password": PASSWORD}
        if self.csrf:
            data["csrf_token"] = self.page_token(client, "/login")
        response = client.post("/login", data=data)
        self.assertEqual(response.status_code, 302, f"login failed for {email}")
        return client

    @staticmethod
    def page_token(client, path):
        page = client.get(path).get_data(as_text=True)
        return re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)

    def db(self):
        return db.connect(self.app.config["DATABASE"])

    def add_job(self, recruiter_id, title="Test Job", skills="Python",
                description="A description that is long enough.", min_exp=0,
                status="open", created_at="2026-01-01 10:00:00"):
        conn = self.db()
        try:
            cur = conn.execute(
                "INSERT INTO jobs (recruiter_id, title, description, required_skills, "
                "min_experience, status, created_at, closed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (recruiter_id, title, description, skills, min_exp, status, created_at,
                 "2026-02-01 10:00:00" if status == "closed" else None),
            )
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()

    def add_application(self, job_id, applicant_id, resume_path="resume.pdf"):
        conn = self.db()
        try:
            cur = conn.execute(
                "INSERT INTO applications (job_id, applicant_id, resume_path) VALUES (?, ?, ?)",
                (job_id, applicant_id, resume_path),
            )
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()

    def row(self, sql, params=()):
        conn = self.db()
        try:
            return conn.execute(sql, params).fetchone()
        finally:
            conn.close()

    def job(self, job_id):
        return self.row("SELECT * FROM jobs WHERE job_id = ?", (job_id,))

    def count(self, table):
        return self.row(f"SELECT COUNT(*) AS n FROM {table}")["n"]  # table names are test constants

    # -- request helpers
    def post(self, client, url, data=None, token=True):
        data = dict(data or {})
        if self.csrf and token:
            data["csrf_token"] = self.page_token(client, "/recruiter/jobs")
        return client.post(url, data=data)

    @staticmethod
    def text(response):
        """Page text with HTML entities decoded (Jinja escapes quotes)."""
        return html.unescape(response.get_data(as_text=True))


# ---------------------------------------------------------------------------
class RecruiterCrudTests(JobTestCase):
    def test_create_job(self):
        response = self.post(self.client_a, "/recruiter/jobs/new", {
            **VALID, "title": "  Junior   Python Developer ", "required_skills": "Python; python\nFlask, SQL",
            "min_experience": "1.5"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/recruiter/jobs"))
        row = self.row("SELECT * FROM jobs")
        self.assertEqual(row["recruiter_id"], self.rec_a)
        self.assertEqual(row["title"], "Junior Python Developer")
        self.assertEqual(row["required_skills"], "Python, Flask, SQL")
        self.assertEqual(row["min_experience"], 1.5)
        self.assertEqual(row["status"], "open")
        self.assertIsNone(row["closed_at"])
        self.assertIn("Job posted.", self.text(self.client_a.get("/recruiter/jobs")))

    def test_new_form_defaults(self):
        page = self.client_a.get("/recruiter/jobs/new").get_data(as_text=True)
        self.assertIn('name="min_experience" value="0"', page)
        self.assertIn('name="csrf_token"', page)

    def test_edit_job(self):
        job_id = self.add_job(self.rec_a, title="Old title", skills="Old")
        page = self.client_a.get(f"/recruiter/jobs/{job_id}/edit").get_data(as_text=True)
        self.assertIn('value="Old title"', page)  # prefilled
        response = self.post(self.client_a, f"/recruiter/jobs/{job_id}/edit", {
            **VALID, "title": "New title", "min_experience": "2"})
        self.assertEqual(response.status_code, 302)
        row = self.job(job_id)
        self.assertEqual((row["title"], row["required_skills"], row["min_experience"]),
                         ("New title", "Python, Flask, SQL", 2.0))
        self.assertIn("Changes saved.", self.text(self.client_a.get("/recruiter/jobs")))

    def test_edit_form_prefills_decimal_experience(self):
        job_id = self.add_job(self.rec_a, min_exp=1.5)
        page = self.client_a.get(f"/recruiter/jobs/{job_id}/edit").get_data(as_text=True)
        self.assertIn('name="min_experience" value="1.5"', page)

    def test_close_confirmation_then_close(self):
        job_id = self.add_job(self.rec_a, title="Closable")
        page = self.text(self.client_a.get(f"/recruiter/jobs/{job_id}/close"))
        self.assertIn("Close this job?", page)
        self.assertIn("A closed job can't be reopened.", page)
        self.assertEqual(self.job(job_id)["status"], "open")  # GET changes nothing

        response = self.post(self.client_a, f"/recruiter/jobs/{job_id}/close")
        self.assertEqual(response.status_code, 302)
        row = self.job(job_id)
        self.assertEqual(row["status"], "closed")
        self.assertRegex(row["closed_at"], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
        self.assertIn("Job closed.", self.text(self.client_a.get("/recruiter/jobs")))

    def test_delete_confirmation_then_delete(self):
        job_id = self.add_job(self.rec_a, title="Doomed")
        self.add_application(job_id, self.app_1)
        page = self.text(self.client_a.get(f"/recruiter/jobs/{job_id}/delete"))
        self.assertIn('This permanently deletes "Doomed", 1 application and their resumes', page)
        self.assertEqual(self.count("jobs"), 1)  # GET changes nothing

        response = self.post(self.client_a, f"/recruiter/jobs/{job_id}/delete")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.count("jobs"), 0)
        self.assertIn("Job deleted.", self.text(self.client_a.get("/recruiter/jobs")))

    def test_delete_page_pluralises_application_count(self):
        job_id = self.add_job(self.rec_a)
        self.assertIn("0 applications", self.text(self.client_a.get(f"/recruiter/jobs/{job_id}/delete")))

    def test_closed_job_can_be_deleted(self):
        job_id = self.add_job(self.rec_a, status="closed")
        self.assertEqual(self.client_a.get(f"/recruiter/jobs/{job_id}/delete").status_code, 200)
        self.post(self.client_a, f"/recruiter/jobs/{job_id}/delete")
        self.assertIsNone(self.job(job_id))

    # -- validation
    def test_create_validation_errors_return_400_and_keep_values(self):
        bad = {"title": "ab", "description": "too short", "required_skills": " , ; ",
               "min_experience": "nan"}
        response = self.post(self.client_a, "/recruiter/jobs/new", bad)
        self.assertEqual(response.status_code, 400)
        page = response.get_data(as_text=True)
        for field in ("title", "description", "required_skills", "min_experience"):
            self.assertIn(f'id="{field}-error"', page)
            self.assertIn("is-invalid", page)
        self.assertIn('aria-invalid="true"', page)
        self.assertIn('aria-describedby="title-error"', page)
        # entered values come back
        self.assertIn('value="ab"', page)
        self.assertIn(">too short</textarea>", page)
        self.assertIn('value="nan"', page)
        self.assertEqual(self.count("jobs"), 0)

    def test_each_invalid_experience_value_is_rejected_by_the_route(self):
        for value in ["-1", "51", "abc", "nan", "inf"]:
            with self.subTest(value=value):
                response = self.post(self.client_a, "/recruiter/jobs/new", {**VALID, "min_experience": value})
                self.assertEqual(response.status_code, 400)
                self.assertIn('id="min_experience-error"', response.get_data(as_text=True))
        self.assertEqual(self.count("jobs"), 0)

    def test_empty_experience_defaults_to_zero(self):
        response = self.post(self.client_a, "/recruiter/jobs/new", {**VALID, "min_experience": ""})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.row("SELECT min_experience FROM jobs")["min_experience"], 0)

    def test_valid_experience_values_accepted(self):
        for value in ["0", "0.5", "3", "50"]:
            with self.subTest(value=value):
                response = self.post(self.client_a, "/recruiter/jobs/new", {**VALID, "min_experience": value})
                self.assertEqual(response.status_code, 302)

    def test_edit_validation_error_keeps_values_and_database(self):
        job_id = self.add_job(self.rec_a, title="Keep me")
        response = self.post(self.client_a, f"/recruiter/jobs/{job_id}/edit", {
            **VALID, "title": "x", "required_skills": "Entered, Skills"})
        self.assertEqual(response.status_code, 400)
        page = response.get_data(as_text=True)
        self.assertIn('value="x"', page)
        self.assertIn('value="Entered, Skills"', page)
        self.assertEqual(self.job(job_id)["title"], "Keep me")

    # -- list
    def test_list_shows_only_own_jobs_newest_first(self):
        self.add_job(self.rec_a, title="Older job", created_at="2026-01-01 10:00:00")
        self.add_job(self.rec_a, title="Newer job", created_at="2026-03-01 10:00:00")
        self.add_job(self.rec_b, title="Other recruiter job")
        page = self.client_a.get("/recruiter/jobs").get_data(as_text=True)
        self.assertIn("Older job", page)
        self.assertNotIn("Other recruiter job", page)
        self.assertLess(page.index("Newer job"), page.index("Older job"))

    def test_list_fields_and_actions(self):
        open_id = self.add_job(self.rec_a, title="Open one", skills="Python, SQL", min_exp=1.5,
                               created_at="2026-11-29 07:02:11")
        closed_id = self.add_job(self.rec_a, title="Closed one", status="closed")
        self.add_application(open_id, self.app_1)
        page = self.client_a.get("/recruiter/jobs").get_data(as_text=True)
        self.assertIn('class="sh-chip">Python</span>', page)
        self.assertIn("Min 1.5 yrs", page)
        self.assertIn("29 Nov 2026", page)
        self.assertIn("badge-job-open", page)
        self.assertIn("badge-job-closed", page)
        self.assertRegex(page, r'<td class="text-end"><a [^>]*>1<span class="visually-hidden">')  # application count (a link since step 5)
        self.assertIn(f"/recruiter/jobs/{open_id}/edit", page)
        self.assertIn(f"/recruiter/jobs/{open_id}/close", page)
        self.assertIn(f"/recruiter/jobs/{closed_id}/delete", page)
        self.assertNotIn(f"/recruiter/jobs/{closed_id}/edit", page)  # no edit/close on closed jobs
        self.assertNotIn(f"/recruiter/jobs/{closed_id}/close", page)

    def test_application_count_not_multiplied_by_join(self):
        job_id = self.add_job(self.rec_a)
        other = self.make_user("Two", "two@example.com", "Applicant")
        self.add_application(job_id, self.app_1)
        self.add_application(job_id, other)
        page = self.client_a.get("/recruiter/jobs").get_data(as_text=True)
        self.assertRegex(page, r'<td class="text-end"><a [^>]*>2<span class="visually-hidden">')

    def test_recruiter_empty_state(self):
        page = self.text(self.client_a.get("/recruiter/jobs"))
        self.assertIn("You haven't posted any jobs yet.", page)
        self.assertIn("Post a job", page)

    def test_dashboard_copy(self):
        page = self.client_a.get("/recruiter/dashboard").get_data(as_text=True)
        self.assertIn("No job postings yet", page)
        self.assertIn('href="/recruiter/jobs/new"', page)
        self.assertNotIn("not part of this build", page)
        self.add_job(self.rec_a)
        page = self.client_a.get("/recruiter/dashboard").get_data(as_text=True)
        self.assertIn("Open jobs", page)
        self.assertIn("1 in total", page)
        self.assertIn("No applications yet", page)
        self.assertNotIn("No job postings yet", page)

    def test_navbar_marks_my_jobs_active_on_job_pages(self):
        job_id = self.add_job(self.rec_a)
        active_jobs = r'class="nav-link active"[^>]*href="/recruiter/jobs">My Jobs'
        active_dash = r'class="nav-link active"[^>]*href="/recruiter/dashboard"'
        for url in ["/recruiter/jobs", "/recruiter/jobs/new", f"/recruiter/jobs/{job_id}/edit",
                    f"/recruiter/jobs/{job_id}/close", f"/recruiter/jobs/{job_id}/delete"]:
            with self.subTest(url=url):
                page = self.client_a.get(url).get_data(as_text=True)
                self.assertRegex(page, active_jobs)
                self.assertNotRegex(page, active_dash)
        page = self.client_a.get("/recruiter/dashboard").get_data(as_text=True)
        self.assertRegex(page, active_dash)
        self.assertNotRegex(page, active_jobs)


# ---------------------------------------------------------------------------
class OwnershipTests(JobTestCase):
    def test_other_recruiter_gets_404_on_every_job_route(self):
        job_id = self.add_job(self.rec_a, title="A's job")
        self.add_application(job_id, self.app_1)
        before = dict(self.job(job_id))
        for action in ("edit", "close", "delete"):
            url = f"/recruiter/jobs/{job_id}/{action}"
            with self.subTest(action=action, method="GET"):
                self.assertEqual(self.client_b.get(url).status_code, 404)
            with self.subTest(action=action, method="POST"):
                self.assertEqual(self.post(self.client_b, url, VALID).status_code, 404)
        self.assertEqual(dict(self.job(job_id)), before)
        self.assertEqual(self.count("applications"), 1)

    def test_owner_still_has_access(self):
        job_id = self.add_job(self.rec_a)
        for action in ("edit", "close", "delete"):
            self.assertEqual(self.client_a.get(f"/recruiter/jobs/{job_id}/{action}").status_code, 200)

    def test_missing_job_is_404_not_403(self):
        for action in ("edit", "close", "delete"):
            url = f"/recruiter/jobs/9999/{action}"
            self.assertEqual(self.client_a.get(url).status_code, 404)
            self.assertEqual(self.post(self.client_a, url, VALID).status_code, 404)

    def test_missing_and_foreign_jobs_look_identical(self):
        job_id = self.add_job(self.rec_a)
        foreign = self.client_b.get(f"/recruiter/jobs/{job_id}/edit")
        missing = self.client_b.get("/recruiter/jobs/9999/edit")
        self.assertEqual(foreign.status_code, missing.status_code)
        self.assertEqual(foreign.get_data(), missing.get_data())


# ---------------------------------------------------------------------------
class RoleTests(JobTestCase):
    def setUp(self):
        super().setUp()
        self.job_id = self.add_job(self.rec_a)
        j = self.job_id
        self.recruiter_urls = ["/recruiter/jobs", "/recruiter/jobs/new", f"/recruiter/jobs/{j}/edit",
                               f"/recruiter/jobs/{j}/close", f"/recruiter/jobs/{j}/delete"]

    def test_applicant_gets_403_on_recruiter_job_routes(self):
        for url in self.recruiter_urls:
            with self.subTest(url=url, method="GET"):
                self.assertEqual(self.client_app.get(url).status_code, 403)
        for url in self.recruiter_urls[1:]:
            with self.subTest(url=url, method="POST"):
                self.assertEqual(self.client_app.post(url, data=VALID).status_code, 403)
        self.assertEqual(self.job(self.job_id)["status"], "open")

    def test_anonymous_is_redirected_to_login(self):
        anon = self.app.test_client()
        for url in self.recruiter_urls + ["/applicant/jobs", f"/applicant/jobs/{self.job_id}"]:
            with self.subTest(url=url):
                response = anon.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/login", response.headers["Location"])

    def test_anonymous_post_is_redirected_and_changes_nothing(self):
        anon = self.app.test_client()
        response = anon.post(f"/recruiter/jobs/{self.job_id}/delete")
        self.assertEqual(response.status_code, 302)
        self.assertIsNotNone(self.job(self.job_id))

    def test_recruiter_gets_403_on_applicant_job_routes(self):
        for url in ["/applicant/jobs", f"/applicant/jobs/{self.job_id}"]:
            with self.subTest(url=url):
                self.assertEqual(self.client_a.get(url).status_code, 403)


# ---------------------------------------------------------------------------
class CsrfTests(JobTestCase):
    csrf = True

    def test_close_without_token_is_rejected(self):
        job_id = self.add_job(self.rec_a)
        response = self.client_a.post(f"/recruiter/jobs/{job_id}/close")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.job(job_id)["status"], "open")

    def test_delete_without_token_is_rejected(self):
        job_id = self.add_job(self.rec_a)
        response = self.client_a.post(f"/recruiter/jobs/{job_id}/delete")
        self.assertEqual(response.status_code, 400)
        self.assertIsNotNone(self.job(job_id))

    def test_wrong_token_is_rejected(self):
        job_id = self.add_job(self.rec_a)
        response = self.client_a.post(f"/recruiter/jobs/{job_id}/delete", data={"csrf_token": "nope"})
        self.assertEqual(response.status_code, 400)
        self.assertIsNotNone(self.job(job_id))

    def test_create_and_edit_without_token_are_rejected(self):
        job_id = self.add_job(self.rec_a, title="Untouched")
        self.assertEqual(self.client_a.post("/recruiter/jobs/new", data=VALID).status_code, 400)
        self.assertEqual(self.client_a.post(f"/recruiter/jobs/{job_id}/edit", data=VALID).status_code, 400)
        self.assertEqual(self.count("jobs"), 1)
        self.assertEqual(self.job(job_id)["title"], "Untouched")

    def test_confirmation_pages_carry_a_token_and_work_with_it(self):
        job_id = self.add_job(self.rec_a)
        for action in ("close", "delete"):
            page = self.client_a.get(f"/recruiter/jobs/{job_id}/{action}").get_data(as_text=True)
            self.assertIn('name="csrf_token"', page)
        token = self.page_token(self.client_a, f"/recruiter/jobs/{job_id}/close")
        response = self.client_a.post(f"/recruiter/jobs/{job_id}/close", data={"csrf_token": token})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.job(job_id)["status"], "closed")

    def test_job_forms_carry_a_token(self):
        self.assertIn('name="csrf_token"', self.client_a.get("/recruiter/jobs/new").get_data(as_text=True))


# ---------------------------------------------------------------------------
class StateRuleTests(JobTestCase):
    def test_closed_job_cannot_be_edited(self):
        job_id = self.add_job(self.rec_a, title="Closed", status="closed")
        response = self.client_a.get(f"/recruiter/jobs/{job_id}/edit")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/recruiter/jobs"))
        page = self.text(self.client_a.get("/recruiter/jobs"))
        self.assertIn("Closed jobs can't be edited.", page)
        self.assertIn("alert-warning", page)

    def test_post_to_edit_a_closed_job_changes_nothing(self):
        job_id = self.add_job(self.rec_a, title="Closed", status="closed")
        response = self.post(self.client_a, f"/recruiter/jobs/{job_id}/edit", {**VALID, "title": "Hacked"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.job(job_id)["title"], "Closed")

    def test_closing_twice_is_harmless(self):
        job_id = self.add_job(self.rec_a)
        self.post(self.client_a, f"/recruiter/jobs/{job_id}/close")
        # Pin closed_at to a known value instead of relying on clock differences.
        conn = self.db()
        conn.execute("UPDATE jobs SET closed_at = '2020-01-01 00:00:00' WHERE job_id = ?", (job_id,))
        conn.commit()
        conn.close()
        response = self.post(self.client_a, f"/recruiter/jobs/{job_id}/close")
        self.assertEqual(response.status_code, 302)
        row = self.job(job_id)
        self.assertEqual(row["status"], "closed")
        self.assertEqual(row["closed_at"], "2020-01-01 00:00:00")
        page = self.text(self.client_a.get("/recruiter/jobs"))
        self.assertIn("already closed", page)
        self.assertNotIn("alert-danger", page)

    def test_close_confirmation_for_closed_job_redirects(self):
        job_id = self.add_job(self.rec_a, status="closed")
        self.assertEqual(self.client_a.get(f"/recruiter/jobs/{job_id}/close").status_code, 302)

    def test_closed_job_disappears_for_applicants(self):
        job_id = self.add_job(self.rec_a, title="Soon closed")
        self.assertIn("Soon closed", self.client_app.get("/applicant/jobs").get_data(as_text=True))
        self.assertEqual(self.client_app.get(f"/applicant/jobs/{job_id}").status_code, 200)
        self.post(self.client_a, f"/recruiter/jobs/{job_id}/close")
        self.assertNotIn("Soon closed", self.client_app.get("/applicant/jobs").get_data(as_text=True))
        self.assertEqual(self.client_app.get(f"/applicant/jobs/{job_id}").status_code, 404)

    def test_missing_job_detail_is_404(self):
        self.assertEqual(self.client_app.get("/applicant/jobs/9999").status_code, 404)


# ---------------------------------------------------------------------------
class DeleteCascadeTests(JobTestCase):
    def setUp(self):
        super().setUp()
        self.uploads = Path(self.app.config["UPLOAD_FOLDER"])
        self.outside_dir = Path(self.tmp) / "elsewhere"
        self.outside_dir.mkdir()
        # The service logs a warning for every skipped path; keep test output clean.
        logger = logging.getLogger("app.services.job_service")
        old_level = logger.level
        logger.setLevel(logging.ERROR)
        self.addCleanup(logger.setLevel, old_level)

    def touch(self, path, text="data"):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def add_children(self, application_id):
        conn = self.db()
        try:
            conn.execute("INSERT INTO parsed_resumes (application_id, full_name) VALUES (?, 'x')", (application_id,))
            conn.execute("INSERT INTO match_results (application_id, match_score) VALUES (?, 70)", (application_id,))
            conn.execute("INSERT INTO interview_questions (application_id, question_type, question_text) "
                         "VALUES (?, 'technical', 'Q?')", (application_id,))
            conn.execute("INSERT INTO resume_feedback (application_id, feedback_text) VALUES (?, 'ok')", (application_id,))
            conn.execute("INSERT INTO email_logs (user_id, application_id, email_type, subject, status) "
                         "VALUES (?, ?, 'received', 's', 'sent')", (self.app_1, application_id))
            conn.commit()
        finally:
            conn.close()

    CHILD_TABLES = ("applications", "parsed_resumes", "match_results",
                    "interview_questions", "resume_feedback", "email_logs")

    def test_delete_removes_all_rows_and_files(self):
        job_id = self.add_job(self.rec_a, title="Big job")
        applicants = [self.make_user(f"App {i}", f"app{i}@example.com", "Applicant") for i in range(2)]
        relative = self.touch(self.uploads / "rel.pdf")
        absolute = self.touch(self.uploads / "sub" / "abs.pdf")
        for applicant, stored in zip(applicants, ["rel.pdf", str(absolute)]):
            self.add_children(self.add_application(job_id, applicant, stored))

        # A second job of the same recruiter must be left alone.
        other_job = self.add_job(self.rec_a, title="Other job")
        other_file = self.touch(self.uploads / "keep.pdf")
        self.add_application(other_job, self.app_1, "keep.pdf")

        response = self.post(self.client_a, f"/recruiter/jobs/{job_id}/delete")
        self.assertEqual(response.status_code, 302)

        self.assertIsNone(self.job(job_id))
        self.assertIsNotNone(self.job(other_job))
        self.assertFalse(relative.exists())
        self.assertFalse(absolute.exists())
        self.assertTrue(other_file.exists())
        self.assertEqual(self.count("applications"), 1)  # only the other job's
        for table in self.CHILD_TABLES[1:]:
            self.assertEqual(self.count(table), 0, table)

    def test_files_outside_upload_folder_are_untouched(self):
        job_id = self.add_job(self.rec_a)
        sibling = self.touch(Path(self.tmp) / "outside_rel.txt")        # reached by ../
        absolute = self.touch(self.outside_dir / "outside_abs.txt")     # absolute path
        applicants = [self.make_user(f"O{i}", f"o{i}@example.com", "Applicant") for i in range(3)]
        stored = ["../outside_rel.txt", str(absolute), "sub/../../outside_rel.txt"]
        for applicant, path in zip(applicants, stored):
            self.add_application(job_id, applicant, path)

        response = self.post(self.client_a, f"/recruiter/jobs/{job_id}/delete")

        self.assertEqual(response.status_code, 302)
        self.assertIsNone(self.job(job_id))  # the database delete still happened
        self.assertTrue(sibling.exists())
        self.assertTrue(absolute.exists())

    def test_symlink_pointing_outside_is_not_followed(self):
        target = self.touch(self.outside_dir / "secret.txt")
        link = self.uploads / "link.pdf"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not available here")
        job_id = self.add_job(self.rec_a)
        self.add_application(job_id, self.app_1, "link.pdf")
        self.post(self.client_a, f"/recruiter/jobs/{job_id}/delete")
        self.assertTrue(target.exists())

    def test_missing_file_does_not_raise(self):
        job_id = self.add_job(self.rec_a)
        self.add_application(job_id, self.app_1, "never-existed.pdf")
        response = self.post(self.client_a, f"/recruiter/jobs/{job_id}/delete")
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(self.job(job_id))

    def test_odd_stored_paths_do_not_raise(self):
        job_id = self.add_job(self.rec_a)
        for i, stored in enumerate(["", ".", "bad\x00name.pdf", "a/" * 50]):
            applicant = self.make_user(f"P{i}", f"p{i}@example.com", "Applicant")
            self.add_application(job_id, applicant, stored)
        response = self.post(self.client_a, f"/recruiter/jobs/{job_id}/delete")
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(self.job(job_id))
        self.assertTrue(self.uploads.exists())  # the upload folder itself survives

    def test_file_error_never_blocks_the_database_delete(self):
        job_id = self.add_job(self.rec_a)
        file = self.touch(self.uploads / "locked.pdf")
        self.add_application(job_id, self.app_1, "locked.pdf")
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("locked")):
            with self.assertLogs("app.services.job_service", level="WARNING"):
                response = self.post(self.client_a, f"/recruiter/jobs/{job_id}/delete")
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(self.job(job_id))
        self.assertEqual(self.count("applications"), 0)
        self.assertTrue(file.exists())  # could not be removed, but nothing broke

    def test_database_delete_happens_before_files_are_removed(self):
        job_id = self.add_job(self.rec_a)
        file = self.touch(self.uploads / "order.pdf")
        self.add_application(job_id, self.app_1, "order.pdf")
        seen = {}
        real = Path.unlink

        def spy(path, *args, **kwargs):
            seen["job_row_when_file_removed"] = self.job(job_id)
            return real(path, *args, **kwargs)

        with mock.patch.object(Path, "unlink", spy):
            self.post(self.client_a, f"/recruiter/jobs/{job_id}/delete")
        self.assertIsNone(seen["job_row_when_file_removed"])
        self.assertFalse(file.exists())


# ---------------------------------------------------------------------------
class ApplicantBrowseTests(JobTestCase):
    def setUp(self):
        super().setUp()
        self.add_job(self.rec_a, title="Python Developer", skills="Python, Django",
                     description="Build REST APIs for the platform.", created_at="2026-03-01 10:00:00")
        self.add_job(self.rec_a, title="Data Analyst", skills="SQL, Excel",
                     description="Analyse data with python scripts.", created_at="2026-02-01 10:00:00")
        self.add_job(self.rec_b, title="Web Designer", skills="HTML, CSS",
                     description="Design pages for clients.", created_at="2026-01-01 10:00:00")
        self.add_job(self.rec_a, title="Closed Role", skills="Python", status="closed")

    def search(self, q):
        return self.client_app.get("/applicant/jobs", query_string={"q": q})

    def titles(self, response):
        page = response.get_data(as_text=True)
        return [t for t in ("Python Developer", "Data Analyst", "Web Designer", "Closed Role") if t in page]

    def test_lists_open_jobs_newest_first_as_cards(self):
        response = self.client_app.get("/applicant/jobs")
        page = response.get_data(as_text=True)
        self.assertEqual(self.titles(response), ["Python Developer", "Data Analyst", "Web Designer"])
        self.assertLess(page.index("Python Developer"), page.index("Data Analyst"))
        self.assertLess(page.index("Data Analyst"), page.index("Web Designer"))
        self.assertIn("3 open jobs", page)
        self.assertIn("Recruiter A", page)
        self.assertIn('class="sh-chip">Django</span>', page)
        self.assertIn("Posted 1 Mar 2026", page)
        self.assertNotIn("Clear search", page)
        self.assertRegex(page, r'href="/applicant/jobs/\d+"')

    def test_search_matches_title_skills_and_description_case_insensitively(self):
        self.assertEqual(self.titles(self.search("python")), ["Python Developer", "Data Analyst"])  # title+desc
        self.assertEqual(self.titles(self.search("PYTHON")), ["Python Developer", "Data Analyst"])
        self.assertEqual(self.titles(self.search("excel")), ["Data Analyst"])                       # skills
        self.assertEqual(self.titles(self.search("clients")), ["Web Designer"])                     # description
        self.assertEqual(self.titles(self.search("pyth")), ["Python Developer", "Data Analyst"])    # substring

    def test_every_word_must_match(self):
        self.assertEqual(self.titles(self.search("python django")), ["Python Developer"])
        self.assertEqual(self.titles(self.search("PYTHON excel")), ["Data Analyst"])  # words match different fields
        self.assertEqual(self.titles(self.search("python html")), [])

    def test_search_never_returns_closed_jobs(self):
        self.assertNotIn("Closed Role", self.search("closed").get_data(as_text=True))

    def test_search_count_and_clear_link(self):
        page = self.text(self.search("python"))
        self.assertIn('2 open jobs matching "python"', page)
        self.assertIn("Clear search", page)
        self.assertIn('value="python"', page)
        self.assertIn("1 open job matching", self.text(self.search("django")))

    def test_search_with_no_matches(self):
        page = self.text(self.search("cobol"))
        self.assertIn('0 open jobs matching "cobol"', page)
        self.assertIn('No jobs match "cobol"', page)
        self.assertIn("Clear search", page)

    def test_blank_search_lists_everything(self):
        for q in ("", "   "):
            page = self.text(self.search(q))
            self.assertIn("3 open jobs", page)
            self.assertNotIn("matching", page)

    def test_percent_and_underscore_are_literal(self):
        self.add_job(self.rec_a, title="100% Remote", skills="Go")
        self.add_job(self.rec_a, title="snake_case Dev", skills="Rust")
        self.assertEqual(self.titles(self.search("%")), [])  # none of the 3 base titles contain %
        self.assertIn("100% Remote", self.text(self.search("%")))
        self.assertEqual(self.text(self.search("%")).count("sh-job-card"), 1)
        self.assertIn("1 open job matching", self.text(self.search("_")))
        self.assertIn("snake_case Dev", self.text(self.search("_")))
        self.assertEqual(self.text(self.search("e_c")).count("sh-job-card"), 1)  # "_" is not "any one char"
        self.assertIn("0 open jobs", self.text(self.search("snake%dev")))

    def test_backslash_is_literal_and_does_not_error(self):
        self.add_job(self.rec_a, title="Windows Admin", description="Maintain C:\\Windows servers daily.")
        response = self.search("\\")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data(as_text=True).count("sh-job-card"), 1)
        self.assertIn("Windows Admin", response.get_data(as_text=True))

    def test_sql_injection_strings_return_nothing_extra(self):
        for q in ["' OR 1=1 --", "x' OR '1'='1", "'; DROP TABLE jobs; --", "\" OR \"\"=\""]:
            with self.subTest(q=q):
                response = self.search(q)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.titles(response), [])
        self.assertEqual(self.count("jobs"), 4)  # table still there with all rows

    def test_overlong_query_is_truncated(self):
        response = self.search("python " + "z" * 300)
        self.assertEqual(response.status_code, 200)
        value = re.search(r'id="q" name="q" value="([^"]*)"', response.get_data(as_text=True)).group(1)
        self.assertLessEqual(len(value), 100)

    def test_extra_words_beyond_five_are_ignored(self):
        # Six words, but the sixth ("nomatch") is dropped, so the first five still match.
        self.assertEqual(self.titles(self.search("python django rest apis platform nomatch")), ["Python Developer"])

    def test_empty_state_when_no_open_jobs(self):
        conn = self.db()
        conn.execute("UPDATE jobs SET status = 'closed'")
        conn.commit()
        conn.close()
        page = self.text(self.client_app.get("/applicant/jobs"))
        self.assertIn("No open jobs right now. Check back soon.", page)

    def test_detail_page(self):
        job_id = self.add_job(self.rec_a, title="Detail Job", skills="Python, Flask", min_exp=2,
                              description="Line one of the job.\nLine two of the job.",
                              created_at="2026-11-29 07:02:11")
        page = self.client_app.get(f"/applicant/jobs/{job_id}").get_data(as_text=True)
        self.assertIn("Detail Job", page)
        self.assertIn("Posted by Recruiter A on 29 Nov 2026", page)
        self.assertIn("Min 2 yrs", page)
        self.assertIn('class="sh-chip">Flask</span>', page)
        self.assertIn("Line one of the job.\nLine two of the job.", page)  # newline kept, CSS shows it
        self.assertIn('class="sh-description"', page)
        self.assertNotIn("<br", page)

    def test_detail_page_has_apply_form_in_the_marked_slot(self):
        # Step 2 asserted an empty placeholder here. Step 3 fills that slot with
        # the real apply form, so this test now checks the form, and that no
        # AI/score UI has appeared yet.
        job_id = self.add_job(self.rec_a)
        page = self.client_app.get(f"/applicant/jobs/{job_id}").get_data(as_text=True)
        section = re.search(r'<section id="apply"[^>]*>(.*?)</section>', page, re.S).group(1)
        self.assertNotIn("Step 3: resume upload form goes here", page)  # placeholder replaced
        self.assertIn('type="file"', section)
        self.assertIn('accept=".pdf,.docx"', section)
        self.assertIn('enctype="multipart/form-data"', section)
        self.assertIn('name="csrf_token"', section)
        self.assertIn("Submit application", section)
        self.assertNotIn("Strengths", page)
        self.assertNotIn("Match score", page)

    def test_applicant_nav_stays_active_on_list_and_detail(self):
        job_id = self.add_job(self.rec_a)
        for url in ("/applicant/jobs", f"/applicant/jobs/{job_id}"):
            page = self.client_app.get(url).get_data(as_text=True)
            self.assertRegex(page, r'class="nav-link active"[^>]*href="/applicant/jobs">Browse Jobs')


# ---------------------------------------------------------------------------
class XssTests(JobTestCase):
    def test_script_content_is_escaped_everywhere(self):
        boss = self.make_user("<b>Boss</b>", "boss@example.com", "Recruiter")
        boss_client = self.login_client("boss@example.com")
        response = self.post(boss_client, "/recruiter/jobs/new", {
            "title": XSS, "description": f"Intro text here. {XSS}\n</textarea>{XSS}",
            "required_skills": f"{XSS}, Python", "min_experience": "0"})
        self.assertEqual(response.status_code, 302)
        job_id = self.row("SELECT job_id FROM jobs WHERE recruiter_id = ?", (boss,))["job_id"]

        pages = {
            "recruiter list": boss_client.get("/recruiter/jobs"),
            "recruiter edit": boss_client.get(f"/recruiter/jobs/{job_id}/edit"),
            "recruiter close": boss_client.get(f"/recruiter/jobs/{job_id}/close"),
            "recruiter delete": boss_client.get(f"/recruiter/jobs/{job_id}/delete"),
            "applicant list": self.client_app.get("/applicant/jobs"),
            "applicant search": self.client_app.get("/applicant/jobs", query_string={"q": "script"}),
            "applicant detail": self.client_app.get(f"/applicant/jobs/{job_id}"),
        }
        for name, resp in pages.items():
            with self.subTest(page=name):
                self.assertEqual(resp.status_code, 200)
                body = resp.get_data(as_text=True)
                self.assertNotIn("<script>alert(1)", body)
                self.assertNotIn("</textarea><script>", body)
                if name != "recruiter edit":  # the edit page holds title/skills in attributes
                    self.assertIn(XSS_ESCAPED, body)
        self.assertIn("&lt;b&gt;Boss&lt;/b&gt;", pages["applicant detail"].get_data(as_text=True))
        self.assertNotIn("<b>Boss</b>", pages["applicant list"].get_data(as_text=True))

    def test_form_errors_re_render_escaped_values(self):
        response = self.post(self.client_a, "/recruiter/jobs/new", {
            "title": XSS, "description": XSS, "required_skills": " ", "min_experience": XSS})
        self.assertEqual(response.status_code, 400)
        body = response.get_data(as_text=True)
        self.assertNotIn("<script>alert(1)", body)
        self.assertIn(XSS_ESCAPED, body)

    def test_search_text_is_escaped(self):
        body = self.client_app.get("/applicant/jobs", query_string={"q": XSS}).get_data(as_text=True)
        self.assertNotIn("<script>alert(1)", body)


# ---------------------------------------------------------------------------
class SeedTests(JobTestCase):
    def counts(self):
        return (self.count("users"), self.count("jobs"),
                self.row("SELECT COUNT(*) AS n FROM jobs WHERE status = 'closed'")["n"])

    def seed(self):
        result = self.app.test_cli_runner().invoke(args=["seed-demo"])
        self.assertEqual(result.exit_code, 0, result.output)
        return result.output

    def test_seed_is_idempotent_for_users_and_jobs(self):
        base_users = self.count("users")
        output = self.seed()
        users_1, jobs_1, closed_1 = self.counts()
        self.assertEqual(users_1, base_users + 5)
        self.assertEqual((jobs_1, closed_1), (6, 1))
        self.assertIn("Added 6 demo job(s)", output)

        output = self.seed()
        self.assertEqual(self.counts(), (users_1, jobs_1, closed_1))
        self.assertIn("Added 0 demo job(s)", output)
        self.assertEqual(self.count("applications"), 0)

    def test_seed_skips_jobs_that_already_exist_by_title(self):
        recruiter = self.make_user("Noman Tariq", "noman.tariq@example.com", "Recruiter")
        self.add_job(recruiter, title="QA Intern")
        self.seed()
        self.assertEqual(self.count("jobs"), 6)  # 5 new + the existing QA Intern
        self.assertEqual(self.row("SELECT COUNT(*) AS n FROM jobs WHERE title = 'QA Intern'")["n"], 1)

    def test_seeded_jobs_are_valid_and_visible(self):
        self.seed()
        conn = self.db()
        rows = conn.execute("SELECT * FROM jobs").fetchall()
        conn.close()
        for row in rows:
            self.assertTrue(20 <= len(row["description"]) <= 5000)
            self.assertTrue(row["required_skills"])
        closed = self.row("SELECT * FROM jobs WHERE status = 'closed'")
        self.assertEqual(closed["title"], "Content Writer")
        self.assertIsNotNone(closed["closed_at"])
        page = self.client_app.get("/applicant/jobs").get_data(as_text=True)
        self.assertIn("5 open jobs", page)
        self.assertNotIn("Content Writer", page)
        junior = self.row("SELECT * FROM jobs WHERE title = 'Junior Python Developer'")
        self.assertEqual((junior["required_skills"], junior["min_experience"]), ("Python, Flask, SQL, Git", 1))
