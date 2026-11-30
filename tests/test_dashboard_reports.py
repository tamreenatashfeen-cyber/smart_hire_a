"""Step 8: the recruiter dashboard (KPIs and three charts) and the CSV / PDF exports of a job's
ranked list. Plain unittest, no network. Data is inserted with plain SQL so the tests do not depend on
how earlier steps create rows; sessions are made by posting to /login like a browser."""
import csv
import html
import io
import json
import re
import unittest
from contextlib import closing
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from app.db import connect
from app.services import analytics_service, export_service, review_service
from tests.base import AppTestCase

try:
    import reportlab  # noqa: F401
    HAVE_REPORTLAB = True
except ImportError:  # the CSV and dashboard tests still run
    HAVE_REPORTLAB = False

PASSWORD = "password123"
_HASH = generate_password_hash(PASSWORD, method="pbkdf2:sha256:1000")  # fast: tests only
NAME_CELL = re.compile(r'<th scope="row" class="sh-table-title">([^<]*)<')


class ReportsTestCase(AppTestCase):
    """Helpers: users, jobs and applications by SQL; a logged-in client per user."""

    def setUp(self):
        super().setUp()
        self._n = 0
        self.rid = self.add_user("Rita Recruiter", "rita@example.com", "Recruiter")
        self.client = self.client_for("rita@example.com")

    # --- helpers ---
    def _exec(self, sql, params=()):
        with closing(connect(self.app.config["DATABASE"])) as conn:
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.lastrowid

    def add_user(self, name, email, role):
        return self._exec("INSERT INTO users (full_name, email, password_hash, role) VALUES (?, ?, ?, ?)",
                          (name, email, _HASH, role))

    def client_for(self, email):
        client = self.app.test_client()
        response = client.post("/login", data={"email": email, "password": PASSWORD})
        self.assertIn(response.status_code, (302, 303), "test login failed")
        return client

    def add_job(self, title="Python Developer", status="open", recruiter_id=None):
        closed = "2026-01-02 00:00:00" if status == "closed" else None
        return self._exec(
            "INSERT INTO jobs (recruiter_id, title, description, required_skills, min_experience, status, closed_at) "
            "VALUES (?, ?, 'desc', 'Python', 0, ?, ?)", (recruiter_id or self.rid, title, status, closed))

    def add_app(self, job_id, score=None, proc="done", status="pending", skills=None, years=None,
                name=None, account_name=None, email=None, applicant_id=None, applied_at=None):
        """One application. `score` adds a match result; `name`, `skills` or `years` add a parsed resume.
        `skills` may be a list or raw text (to store corrupt JSON)."""
        self._n += 1
        if applicant_id is None:
            applicant_id = self.add_user(account_name or f"Applicant {self._n}",
                                         email or f"applicant{self._n}@example.com", "Applicant")
        if applied_at:
            app_id = self._exec(
                "INSERT INTO applications (job_id, applicant_id, resume_path, status, processing_status, applied_at) "
                "VALUES (?, ?, 'x.pdf', ?, ?, ?)", (job_id, applicant_id, status, proc, applied_at))
        else:
            app_id = self._exec(
                "INSERT INTO applications (job_id, applicant_id, resume_path, status, processing_status) "
                "VALUES (?, ?, 'x.pdf', ?, ?)", (job_id, applicant_id, status, proc))
        if name is not None or skills is not None or years is not None:
            raw = json.dumps(skills) if isinstance(skills, list) else skills
            self._exec("INSERT INTO parsed_resumes (application_id, full_name, skills, experience_years) "
                       "VALUES (?, ?, ?, ?)", (app_id, name, raw, years))
        if score is not None:
            self._exec("INSERT INTO match_results (application_id, match_score) VALUES (?, ?)", (app_id, score))
        return app_id

    def data(self, recruiter_id=None):
        with self.app.app_context():
            return analytics_service.dashboard_data(recruiter_id or self.rid)

    @staticmethod
    def kpi(data, key):
        return next(k["value"] for k in data["kpis"] if k["key"] == key)

    def page(self, client=None):
        return (client or self.client).get("/recruiter/dashboard").get_data(as_text=True)

    def csv_rows(self, response):
        text = response.get_data(as_text=True).lstrip("\ufeff")
        return list(csv.reader(io.StringIO(text, newline="")))


class DashboardAccessTests(ReportsTestCase):
    def test_logged_out_is_redirected_to_login(self):
        response = self.app.test_client().get("/recruiter/dashboard")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_applicant_gets_403(self):
        self.add_user("Sara Applicant", "sara@example.com", "Applicant")
        response = self.client_for("sara@example.com").get("/recruiter/dashboard")
        self.assertEqual(response.status_code, 403)

    def test_two_recruiters_see_only_their_own_numbers(self):
        other = self.add_user("Omar Other", "omar@example.com", "Recruiter")
        mine = self.add_job("My Own Job")
        theirs = self.add_job("Their Secret Job", recruiter_id=other)
        for _ in range(3):
            self.add_app(mine, score=80, status="shortlisted")
        for _ in range(2):
            self.add_app(theirs, score=20)
        self.assertEqual(self.kpi(self.data(), "applications"), "3")
        self.assertEqual(self.kpi(self.data(other), "applications"), "2")
        mine_html = self.page()
        self.assertIn("My Own Job", mine_html)
        self.assertNotIn("Their Secret Job", mine_html)
        theirs_html = self.page(self.client_for("omar@example.com"))
        self.assertIn("Their Secret Job", theirs_html)
        self.assertNotIn("My Own Job", theirs_html)


class KpiTests(ReportsTestCase):
    def test_each_kpi_against_known_data(self):
        open_job = self.add_job("Open One")
        self.add_job("Open Two")
        closed_job = self.add_job("Closed One", status="closed")
        self.add_app(open_job, score=80, status="shortlisted")
        self.add_app(open_job, score=60)
        self.add_app(open_job, proc="queued")
        self.add_app(open_job, proc="failed", score=10)   # stale score from an old run: not analysed
        self.add_app(closed_job, score=100, status="shortlisted")
        data = self.data()
        self.assertEqual(self.kpi(data, "open_jobs"), "2")
        self.assertEqual(self.kpi(data, "applications"), "5")
        self.assertEqual(self.kpi(data, "shortlisted"), "2")
        self.assertEqual(self.kpi(data, "average_score"), "80.0")  # (80 + 60 + 100) / 3 only

    def test_average_is_a_dash_when_nothing_is_analysed(self):
        job = self.add_job()
        self.add_app(job, proc="queued")
        self.assertEqual(self.kpi(self.data(), "average_score"), "-")
        self.assertEqual(self.kpi(self.data(self.add_user("N", "n@example.com", "Recruiter")), "average_score"), "-")

    def test_average_has_one_decimal_rounded_half_up(self):
        job = self.add_job()
        self.add_app(job, score=72)
        self.add_app(job, score=73)
        self.assertEqual(self.kpi(self.data(), "average_score"), "72.5")
        self.add_app(job, score=72)  # 72.333...
        self.assertEqual(self.kpi(self.data(), "average_score"), "72.3")
        self.assertEqual(analytics_service.format_average(72.25), "72.3")


class ChartTests(ReportsTestCase):
    def test_applications_per_job_includes_closed_jobs_busiest_first(self):
        small = self.add_job("Small")
        big = self.add_job("Big", status="closed")
        self.add_job("Nobody")
        for _ in range(3):
            self.add_app(big)
        self.add_app(small)
        rows = self.data()["jobs_chart"]["rows"]
        self.assertEqual([(r["title"], r["count"], r["closed"]) for r in rows],
                         [("Big", 3, True), ("Small", 1, False), ("Nobody", 0, False)])
        self.assertEqual(rows[0]["pct"], 100)
        self.assertEqual(rows[2]["pct"], 0)

    def test_only_the_top_ten_jobs_are_shown(self):
        for index in range(12):
            self.add_app(self.add_job(f"Job {index}"))
        chart = self.data()["jobs_chart"]
        self.assertEqual((len(chart["rows"]), chart["shown"], chart["total_jobs"]), (10, 10, 12))
        self.assertIn("Showing the 10 busiest of 12 jobs", self.page())

    def test_each_bar_links_to_the_ranked_list(self):
        job = self.add_job("Linked Job")
        self.add_app(job)
        self.assertIn(f'href="/recruiter/jobs/{job}/applicants"', self.page())

    def test_skills_merge_case_count_once_per_applicant_and_ignore_corrupt_json(self):
        job, other = self.add_job("A"), self.add_job("B")
        first = self.add_user("First", "first@example.com", "Applicant")
        self.add_app(job, score=50, applicant_id=first, skills=["Python", "python", " PYTHON ", "SQL", ""])
        self.add_app(other, score=50, applicant_id=first, skills=["Python"])  # same applicant, second job
        self.add_app(job, score=50, skills=["python", "Sql", 5, None])
        self.add_app(job, score=50, skills="this is not json")
        self.add_app(job, score=50, skills="")
        self.add_app(job, score=50, skills='{"skills": ["Hidden"]}')
        self.add_app(job, score=50, skills='[1, null, "Git"]')
        self.add_app(job, score=50)  # no parsed resume at all
        self.add_app(job, proc="queued", skills=["Queued Only"])  # not analysed: not counted
        rows = {r["label"]: r["count"] for r in self.data()["skills_chart"]["rows"]}
        self.assertEqual(rows["python"], 2)      # most common spelling; 2 applicants, not 4 mentions
        self.assertNotIn("Python", rows)
        self.assertEqual(rows["SQL"], 2)         # "SQL" and "Sql" merge; tie in spelling goes alphabetically
        self.assertEqual(rows["Git"], 1)
        for absent in ("Hidden", "Queued Only", ""):
            self.assertNotIn(absent, rows)

    def test_skills_chart_shows_at_most_eight(self):
        self.add_app(self.add_job(), score=50, skills=[f"Skill{i}" for i in range(12)])
        self.assertEqual(len(self.data()["skills_chart"]["rows"]), 8)

    def test_score_buckets_at_the_edges(self):
        job = self.add_job()
        for score in (0, 9, 10, 99, 100):
            self.add_app(job, score=score)
        rows = self.data()["scores_chart"]["rows"]
        self.assertEqual([r["label"] for r in rows],
                         ["0-9", "10-19", "20-29", "30-39", "40-49", "50-59", "60-69", "70-79", "80-89", "90-100"])
        self.assertEqual([r["count"] for r in rows], [2, 1, 0, 0, 0, 0, 0, 0, 0, 2])  # 100 is in the last bucket
        self.assertEqual([r["band"]["label"] for r in rows],
                         ["Low"] * 4 + ["Medium"] * 3 + ["High"] * 3)

    def test_band_boundaries(self):
        for score, label in ((0, "Low"), (39, "Low"), (40, "Medium"), (69, "Medium"), (70, "High"), (100, "High")):
            self.assertEqual(analytics_service.band_for(score)["label"], label)

    def test_bands_are_named_in_text_on_the_page(self):
        self.add_app(self.add_job(), score=85)
        page = self.page()
        for word in ("High", "Medium", "Low"):
            self.assertIn(word, page)


class EmptyStateTests(ReportsTestCase):
    def test_no_jobs_yet_links_to_create_one(self):
        page = self.page()
        self.assertIn("No job postings yet", page)
        self.assertIn('href="/recruiter/jobs/new"', page)
        self.assertEqual(self.kpi(self.data(), "applications"), "0")

    def test_jobs_but_no_applications(self):
        self.add_job()
        page = self.page()
        self.assertIn("No applications yet", page)
        self.assertNotIn("Match score distribution", page)

    def test_applications_but_none_analysed(self):
        job = self.add_job()
        self.add_app(job, proc="queued")
        self.add_app(job, proc="failed")
        data = self.data()
        self.assertEqual(self.kpi(data, "average_score"), "-")
        self.assertFalse(data["scores_chart"]["has_data"])
        page = self.page()
        self.assertIn("No analysed applications yet", page)
        self.assertIn("No skills yet", page)
        self.assertIn("Applications per job", page)


class EscapingAndDeletionTests(ReportsTestCase):
    def test_labels_are_escaped(self):
        job = self.add_job("<script>alert(1)</script>")
        self.add_app(job, score=60, skills=["<img src=x onerror=alert(1)>"])
        page = self.page()
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertNotIn("<img src=x", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", page)

    def test_numbers_follow_a_deleted_job(self):
        keep, drop = self.add_job("Keep"), self.add_job("Drop")
        self.add_app(keep, score=90, status="shortlisted")
        self.add_app(drop, score=10)
        self.add_app(drop, score=20)
        self.assertEqual(self.kpi(self.data(), "applications"), "3")
        response = self.client.post(f"/recruiter/jobs/{drop}/delete")
        self.assertIn(response.status_code, (302, 303))
        data = self.data()
        self.assertEqual(self.kpi(data, "applications"), "1")
        self.assertEqual(self.kpi(data, "average_score"), "90.0")
        self.assertEqual([r["title"] for r in data["jobs_chart"]["rows"]], ["Keep"])


class ExportAccessTests(ReportsTestCase):
    def setUp(self):
        super().setUp()
        self.job = self.add_job("Mine")
        self.add_app(self.job, score=70, name="Visible Person")
        self.urls = [f"/recruiter/jobs/{self.job}/applicants/export.csv",
                     f"/recruiter/jobs/{self.job}/applicants/export.pdf"]

    def test_another_recruiter_gets_404_for_open_and_closed_jobs(self):
        closed = self.add_job("Mine closed", status="closed")
        self.add_user("Omar Other", "omar@example.com", "Recruiter")
        other = self.client_for("omar@example.com")
        for job_id in (self.job, closed):
            for kind in ("csv", "pdf"):
                self.assertEqual(other.get(f"/recruiter/jobs/{job_id}/applicants/export.{kind}").status_code, 404)

    def test_unknown_job_is_404(self):
        self.assertEqual(self.client.get("/recruiter/jobs/9999/applicants/export.csv").status_code, 404)

    def test_applicant_gets_403(self):
        self.add_user("Sara Applicant", "sara@example.com", "Applicant")
        client = self.client_for("sara@example.com")
        for url in self.urls:
            self.assertEqual(client.get(url).status_code, 403)

    def test_logged_out_is_redirected(self):
        for url in self.urls:
            self.assertEqual(self.app.test_client().get(url).status_code, 302)

    def test_owner_can_export_a_closed_job(self):
        closed = self.add_job("Done", status="closed")
        self.add_app(closed, score=55, name="Closed Person")
        response = self.client.get(f"/recruiter/jobs/{closed}/applicants/export.csv")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Closed Person", response.get_data(as_text=True))


class CsvExportTests(ReportsTestCase):
    def setUp(self):
        super().setUp()
        self.job = self.add_job("Python Developer")
        self.url = f"/recruiter/jobs/{self.job}/applicants/export.csv"

    def get(self, query=""):
        return self.client.get(self.url + query)

    def test_encoding_bom_line_endings_and_headers(self):
        self.add_app(self.job, score=88, name="Zoë Łukasz", years=2.5, email="zoe@example.com")
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", response.data)
        self.assertNotIn(b"\r\r", response.data)
        self.assertEqual(response.headers["Content-Type"], "text/csv; charset=utf-8")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("no-store", response.headers["Cache-Control"])
        rows = self.csv_rows(response)
        self.assertEqual(rows[0], ["Rank", "Name", "Email", "Match score", "Experience (years)", "Status", "Applied date"])
        self.assertEqual(rows[1][:5], ["1", "Zoë Łukasz", "zoe@example.com", "88", "2.5"])
        self.assertEqual(rows[1][5], "Pending")
        self.assertRegex(rows[1][6], r"^\d{4}-\d{2}-\d{2}$")

    def test_filename_and_disposition_are_safe(self):
        self.add_app(self.job, score=50)
        title_job = self.add_job('Café <Ünïcode> "Jobs" / ../ ' + "x" * 200)
        for job_id in (self.job, title_job):
            response = self.client.get(f"/recruiter/jobs/{job_id}/applicants/export.csv")
            disposition = response.headers["Content-Disposition"]
            match = re.fullmatch(r'attachment; filename="([A-Za-z0-9._-]+)"', disposition)
            self.assertIsNotNone(match, disposition)
            name = match.group(1)
            self.assertLessEqual(len(name), 80)
            self.assertRegex(name, r"^ranked-applicants-[a-z0-9-]+-\d{4}-\d{2}-\d{2}\.csv$")
        self.assertEqual(export_service.slugify("!!!"), "job")

    def test_order_is_analysed_by_score_then_unanalysed_at_the_bottom(self):
        self.add_app(self.job, score=40, name="Low Score")
        self.add_app(self.job, proc="queued", name="Waiting")
        self.add_app(self.job, score=95, name="Top Score")
        self.add_app(self.job, proc="failed", score=99, name="Failed Run")  # stale score: unanalysed
        rows = self.csv_rows(self.get())[1:]
        self.assertEqual([r[1] for r in rows], ["Top Score", "Low Score", "Waiting", "Failed Run"])
        self.assertEqual([r[0] for r in rows], ["1", "2", "", ""])
        self.assertEqual([r[3] for r in rows], ["95", "40", "Not analysed", "Not analysed"])

    def test_filters_are_respected_and_identical_to_the_page(self):
        self.add_app(self.job, score=90, name="Ann Python", skills=["Python"], years=3, status="shortlisted")
        self.add_app(self.job, score=75, name="Bob Python", skills=["python", "SQL"], years=1)
        self.add_app(self.job, score=55, name="Cy Java", skills=["Java"], years=5, status="shortlisted")
        self.add_app(self.job, proc="queued", name="Di Queued", skills=["Python"], years=2)
        page_url = f"/recruiter/jobs/{self.job}/applicants"
        for query in ("", "?min_score=60", "?skill=python", "?status=shortlisted", "?min_experience=2",
                      "?min_score=50&skill=python&status=shortlisted", "?min_score=abc&status=bogus", "?skill=zzz"):
            with self.subTest(query=query):
                page = self.client.get(page_url + query).get_data(as_text=True)
                page_names = [html.unescape(n) for n in NAME_CELL.findall(page)]
                csv_names = [r[1] for r in self.csv_rows(self.get(query))[1:]]
                self.assertEqual(csv_names, page_names)
        self.assertEqual([r[1] for r in self.csv_rows(self.get("?min_score=60"))[1:]], ["Ann Python", "Bob Python"])
        self.assertEqual(len(self.csv_rows(self.get("?min_score=abc&status=bogus"))) - 1, 4)  # ignored, as on the page

    def test_all_rows_are_exported_not_one_page(self):
        total = review_service.PAGE_SIZE + 7
        for index in range(total):
            self.add_app(self.job, score=index % 100, name=f"Person {index:03d}")
        rows = self.csv_rows(self.get())[1:]
        self.assertEqual(len(rows), total)
        self.assertEqual(len({r[1] for r in rows}), total)

    def test_cap_limits_rows_and_adds_a_note(self):
        for index in range(6):
            self.add_app(self.job, score=50 + index, name=f"Person {index}")
        with patch.object(export_service, "EXPORT_ROW_CAP", 3):
            rows = self.csv_rows(self.get())
        self.assertEqual(len(rows), 1 + 3 + 1)
        self.assertEqual([r[1] for r in rows[1:4]], ["Person 5", "Person 4", "Person 3"])
        self.assertIn("only the first 3 of 6 matching applicants", rows[-1][0])
        with patch.object(export_service, "EXPORT_ROW_CAP", 6):  # exactly at the cap: no note
            self.assertEqual(len(self.csv_rows(self.get())), 1 + 6)

    def test_formula_injection_cells_are_quoted(self):
        for name, email in (("=HYPERLINK(\"http://x\")", "a1@example.com"), ("+1+1", "+plus@example.com"),
                            ("-2+3", "a3@example.com"), ("@SUM(A1)", "a4@example.com")):
            self.add_app(self.job, score=60, name=name, email=email)
        self.add_app(self.job, proc="queued", account_name="\tTabbed", email="tab@example.com")
        self.add_app(self.job, proc="queued", account_name="\rCarriage", email="cr@example.com")
        self.add_app(self.job, proc="queued", account_name="Mail Person", email="=cmd@example.com")
        rows = self.csv_rows(self.get())[1:]
        for row in rows:
            self.assertNotIn(row[1][:1], ("=", "+", "-", "@", "\t", "\r"), row)
            self.assertNotIn(row[2][:1], ("=", "+", "-", "@", "\t", "\r"), row)
        names = {r[1] for r in rows}
        for expected in ("'=HYPERLINK(\"http://x\")", "'+1+1", "'-2+3", "'@SUM(A1)", "'\tTabbed", "'\rCarriage"):
            self.assertIn(expected, names)
        self.assertIn("'+plus@example.com", {r[2] for r in rows})
        self.assertIn("'=cmd@example.com", {r[2] for r in rows})
        self.assertEqual(export_service.csv_safe("Plain Name"), "Plain Name")

    def test_real_scores_are_not_quoted(self):
        self.add_app(self.job, score=100, name="Perfect")
        self.add_app(self.job, score=0, name="Zero")
        rows = self.csv_rows(self.get())[1:]
        self.assertEqual([r[3] for r in rows], ["100", "0"])
        self.assertEqual(rows[0][0], "1")

    def test_comma_quote_and_newline_in_a_name_stay_one_cell(self):
        tricky = 'Ann, "AJ"\nSmith'
        self.add_app(self.job, score=70, name=tricky)
        self.add_app(self.job, score=60, name="Plain")
        rows = self.csv_rows(self.get())
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1][1], tricky)
        self.assertEqual(len(rows[1]), 7)

    def test_empty_result_is_still_a_valid_file(self):
        rows = self.csv_rows(self.get())
        self.assertEqual(len(rows), 1)
        self.add_app(self.job, score=10, name="Someone")
        self.assertEqual(len(self.csv_rows(self.get("?min_score=90"))), 1)

    def test_filter_descriptions(self):
        filters, _ = review_service.parse_filters({"min_score": "60", "skill": "python", "min_experience": "1",
                                                   "status": "on_hold"})
        self.assertEqual(export_service.describe_filters(filters),
                         ["Minimum score: 60", "Skill contains: python", "Minimum experience: 1 year", "Status: On Hold"])
        self.assertEqual(export_service.describe_filters({}), [])


@unittest.skipUnless(HAVE_REPORTLAB, "ReportLab is not installed")
class PdfExportTests(ReportsTestCase):
    def setUp(self):
        super().setUp()
        self.job = self.add_job("Python Developer")
        self.url = f"/recruiter/jobs/{self.job}/applicants/export.pdf"

    @staticmethod
    def pages(data):
        return len(re.findall(rb"/Type /Page(?!s)", data))

    def test_valid_pdf_with_safe_headers(self):
        self.add_app(self.job, score=88, name="Hira Siddiqui", years=2)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data.startswith(b"%PDF"))
        self.assertIn(b"%%EOF", response.data[-64:])
        self.assertGreater(len(response.data), 1000)
        self.assertEqual(response.headers["Content-Type"], "application/pdf")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertRegex(response.headers["Content-Disposition"],
                         r'^attachment; filename="ranked-applicants-python-developer-\d{4}-\d{2}-\d{2}\.pdf"$')

    def test_content_title_filters_footer_and_band_text(self):
        self.add_app(self.job, score=88, name="Hira Siddiqui")
        self.add_app(self.job, proc="queued", name="Waiting Person")
        data = self.client.get(self.url + "?min_score=0&status=pending").data
        for text in (b"Ranked applicants", b"Python Developer", b"Filters: Status: Pending",
                     b"AI analysis is advice only. The recruiter makes every decision.",
                     b"Page 1 of 1", b"88 - ", b"High", b"Not analysed"):
            self.assertIn(text, data)

    def test_many_rows_span_pages_and_repeat_the_header(self):
        for index in range(150):
            self.add_app(self.job, score=index % 100, name=f"Applicant Number {index:03d}")
        data = self.client.get(self.url).data
        self.assertGreater(self.pages(data), 2)
        self.assertIn(b"Page 3 of", data)
        self.assertGreaterEqual(data.count(b"Match score"), self.pages(data))  # header on every page

    def test_non_ascii_and_markup_like_names_do_not_crash(self):
        for name in ("Zoë Łukasz", "张伟", "مریم خان", "😀 Emoji", "A & B <b>bold</b>", "x" * 300, "Line\nBreak\tTab"):
            self.add_app(self.job, score=60, name=name)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data.startswith(b"%PDF"))

    def test_very_long_name_and_title_do_not_crash(self):
        job = self.add_job("T" * 5000)
        self.add_app(job, score=60, name="x" * 100000)
        response = self.client.get(f"/recruiter/jobs/{job}/applicants/export.pdf")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data.startswith(b"%PDF"))

    def test_unsupported_characters_become_plain_letters_or_question_marks(self):
        from app.services import pdf_report
        self.assertEqual(pdf_report.drawable("Zoë"), "Zoë")            # inside Windows-1252
        self.assertEqual(pdf_report.drawable("Ġ"), "G")                # base letter exists
        self.assertEqual(pdf_report.drawable("张伟"), "??")
        self.assertEqual(pdf_report.drawable("a\x00b\nc"), "ab c")

    def test_cap_note_and_filters_follow_the_csv(self):
        for index in range(4):
            self.add_app(self.job, score=50 + index, name=f"P{index}")
        with patch.object(export_service, "EXPORT_ROW_CAP", 2):
            data = self.client.get(self.url).data
        self.assertIn(b"only the first 2 of 4 matching applicants", data)

    def test_empty_result_is_still_a_valid_pdf(self):
        data = self.client.get(self.url).data
        self.assertTrue(data.startswith(b"%PDF"))
        self.assertIn(b"No applicants match these filters", data)
        self.assertEqual(self.pages(data), 1)


class ExportButtonTests(ReportsTestCase):
    def test_buttons_carry_the_current_filters(self):
        job = self.add_job()
        self.add_app(job, score=60, name="Someone")
        base = f"/recruiter/jobs/{job}/applicants"
        plain = self.client.get(base).get_data(as_text=True)
        self.assertIn("Export CSV", plain)
        self.assertIn("Export PDF", plain)
        self.assertIn(f'href="{base}/export.csv"', plain)
        self.assertIn(f'href="{base}/export.pdf"', plain)
        filtered = self.client.get(base + "?min_score=50").get_data(as_text=True)
        self.assertIn(f'href="{base}/export.csv?min_score=50"', filtered)
        self.assertIn(f'href="{base}/export.pdf?min_score=50"', filtered)


if __name__ == "__main__":
    unittest.main()
