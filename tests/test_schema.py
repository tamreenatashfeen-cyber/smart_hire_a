import sqlite3
import unittest

from tests.base import AppTestCase
from app.db import connect


class SchemaTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.db = connect(self.app.config["DATABASE"])
        self.db.execute("INSERT INTO users (full_name,email,password_hash,role) VALUES ('R','r@x.com','h','Recruiter')")
        self.db.execute("INSERT INTO users (full_name,email,password_hash,role) VALUES ('A','a@x.com','h','Applicant')")
        self.db.execute("INSERT INTO jobs (recruiter_id,title,description) VALUES (1,'Dev','desc')")
        self.db.commit()

    def tearDown(self):
        self.db.close()
        super().tearDown()

    def add_app(self, applicant=2, job=1):
        cur = self.db.execute(
            "INSERT INTO applications (job_id,applicant_id,resume_path) VALUES (?,?, 'x.pdf')",
            (job, applicant))
        self.db.commit()
        return cur.lastrowid

    def test_all_eight_tables_exist(self):
        names = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for t in ("users", "jobs", "applications", "parsed_resumes", "match_results",
                  "interview_questions", "resume_feedback", "email_logs"):
            self.assertIn(t, names)

    def test_foreign_keys_are_enforced(self):
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO jobs (recruiter_id,title,description) VALUES (999,'x','y')")

    def test_role_is_restricted(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO users (full_name,email,password_hash,role) VALUES ('x','x@x.com','h','Admin')")

    def test_email_unique_case_insensitive(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO users (full_name,email,password_hash,role) VALUES ('x','A@X.COM','h','Applicant')")

    def test_apply_once_per_job(self):
        self.add_app()
        with self.assertRaises(sqlite3.IntegrityError):
            self.add_app()

    def test_application_defaults_and_status_values(self):
        app_id = self.add_app()
        row = self.db.execute("SELECT status, processing_status FROM applications WHERE application_id=?", (app_id,)).fetchone()
        self.assertEqual((row[0], row[1]), ("pending", "queued"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE applications SET status='maybe' WHERE application_id=?", (app_id,))

    def test_match_score_must_be_0_to_100(self):
        app_id = self.add_app()
        for bad in (-1, 101):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("INSERT INTO match_results (application_id,match_score) VALUES (?,?)", (app_id, bad))
        self.db.execute("INSERT INTO match_results (application_id,match_score) VALUES (?,100)", (app_id,))

    def test_one_result_per_application(self):
        app_id = self.add_app()
        self.db.execute("INSERT INTO match_results (application_id,match_score) VALUES (?,50)", (app_id,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO match_results (application_id,match_score) VALUES (?,60)", (app_id,))

    def test_question_type_and_email_values_restricted(self):
        app_id = self.add_app()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO interview_questions (application_id,question_type,question_text) VALUES (?,'other','q')", (app_id,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO email_logs (user_id,email_type,subject,status) VALUES (2,'spam','s','sent')")

    def test_deleting_a_job_removes_all_its_application_data(self):
        app_id = self.add_app()
        self.db.execute("INSERT INTO parsed_resumes (application_id,full_name) VALUES (?, 'A')", (app_id,))
        self.db.execute("INSERT INTO match_results (application_id,match_score) VALUES (?,80)", (app_id,))
        self.db.execute("INSERT INTO interview_questions (application_id,question_type,question_text) VALUES (?,'technical','q')", (app_id,))
        self.db.execute("INSERT INTO resume_feedback (application_id,feedback_text) VALUES (?, 'f')", (app_id,))
        self.db.execute("INSERT INTO email_logs (user_id,application_id,email_type,subject,status) VALUES (2,?,'received','s','sent')", (app_id,))
        self.db.execute("INSERT INTO email_logs (user_id,application_id,email_type,subject,status) VALUES (1,NULL,'daily_summary','s','sent')")
        self.db.commit()
        self.db.execute("DELETE FROM jobs WHERE job_id=1")
        self.db.commit()
        for table in ("applications", "parsed_resumes", "match_results", "interview_questions", "resume_feedback"):
            self.assertEqual(self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)
        # the daily summary log (no application) is kept
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM email_logs").fetchone()[0], 1)

    def test_init_db_is_safe_to_run_twice(self):
        with self.app.app_context():
            from app import db
            db.init_db()
            db.init_db()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM users").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
