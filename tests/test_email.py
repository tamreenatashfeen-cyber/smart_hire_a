"""Step 7 tests: email notifications, the daily summary, the scheduler, the CLI commands and the
migration. No network, no real SMTP (smtplib.SMTP is replaced by FakeSMTP), no sleeping.
Run: python -m unittest discover -s tests -t ."""
import os
import re
import smtplib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from app import create_app, db, scheduler
from app.services import email_service

PASSWORD = "S3cretPassw0rd!"
NOW = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)


class FakeSMTP:
    instances = []
    fail_on = None      # None | "connect" | "login" | "send"
    error = None        # the exception to raise there

    def __init__(self, host, port, timeout=None, **kwargs):
        if FakeSMTP.fail_on == "connect":
            raise FakeSMTP.error
        self.host, self.port, self.timeout = host, port, timeout
        self.sent, self.logged_in = [], None
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def ehlo(self):
        return (250, b"ok")

    def starttls(self, context=None):
        pass

    def login(self, user, password):
        if FakeSMTP.fail_on == "login":
            raise FakeSMTP.error
        self.logged_in = user

    def send_message(self, msg):
        if FakeSMTP.fail_on == "send":
            raise FakeSMTP.error
        self.sent.append(msg)


class EmailCase(unittest.TestCase):
    extra_config = {}

    def setUp(self):
        FakeSMTP.instances, FakeSMTP.fail_on, FakeSMTP.error = [], None, None
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.root, self.db_path, self.outbox = root, root / "test.db", root / "outbox"
        config = {
            "DATABASE": str(self.db_path), "UPLOAD_FOLDER": str(root / "uploads"),
            "MAIL_OUTBOX_FOLDER": str(self.outbox), "EMAIL_BACKEND": "file",
            "EMAIL_AUTO_SEND": True, "EMAIL_RUN_SYNC": True,
        }
        config.update(self.extra_config)
        self.app = create_app("testing", test_config=config)
        ctx = self.app.app_context()
        ctx.push()
        self.addCleanup(ctx.pop)  # runs before the temp folder is removed

    # --- database helpers (plain SQL is fine in tests) ---
    def run_sql(self, query, params=()):
        with closing(db.connect(str(self.db_path))) as conn:
            cur = conn.execute(query, params)
            conn.commit()
            return cur.lastrowid

    def rows(self, query, params=()):
        with closing(db.connect(str(self.db_path))) as conn:
            return conn.execute(query, params).fetchall()

    def add_user(self, name, email, role="Applicant"):
        return self.run_sql("INSERT INTO users (full_name, email, password_hash, role) VALUES (?, ?, ?, ?)",
                            (name, email, "x", role))

    def add_job(self, recruiter_id, title):
        return self.run_sql("INSERT INTO jobs (recruiter_id, title, description) VALUES (?, ?, ?)",
                            (recruiter_id, title, "description"))

    def add_application(self, job_id, applicant_id, applied_at="2026-11-30 10:00:00", score=None):
        app_id = self.run_sql(
            "INSERT INTO applications (job_id, applicant_id, resume_path, applied_at, processing_status) "
            "VALUES (?, ?, ?, ?, ?)",
            (job_id, applicant_id, "r.pdf", applied_at, "done" if score is not None else "queued"))
        if score is not None:
            self.run_sql("INSERT INTO match_results (application_id, match_score) VALUES (?, ?)", (app_id, score))
        return app_id

    def logs(self):
        return self.rows("SELECT user_id, application_id, email_type, subject, status, error_message "
                         "FROM email_logs ORDER BY email_id")

    # --- outbox helpers ---
    def outbox_files(self):
        return sorted(self.outbox.glob("*")) if self.outbox.exists() else []

    def outbox_texts(self):
        return [p.read_text(encoding="utf-8") for p in self.outbox_files() if p.suffix == ".txt"]

    def text_for(self, address):
        for text in self.outbox_texts():
            if f"To: {address}\n" in text:
                return text
        self.fail(f"no email file for {address}")

    def use_fake_smtp(self):
        patcher = mock.patch.object(email_service.smtplib, "SMTP", FakeSMTP)
        patcher.start()
        self.addCleanup(patcher.stop)


class ApplicantEmailTests(EmailCase):
    def setUp(self):
        super().setUp()
        self.recruiter = self.add_user("Noman Tariq", "noman@example.com", "Recruiter")
        self.sara = self.add_user("Sara Malik", "sara@example.com")
        self.job = self.add_job(self.recruiter, "Junior Python Developer")
        self.application = self.add_application(self.job, self.sara)

    def test_received_goes_to_the_applicant(self):
        self.assertTrue(email_service.notify_application_received(self.app, self.application))
        (row,) = self.logs()
        self.assertEqual((row["user_id"], row["application_id"], row["email_type"], row["status"]),
                         (self.sara, self.application, "received", "sent"))
        self.assertIsNone(row["error_message"])
        (text,) = self.outbox_texts()
        self.assertIn("To: sara@example.com\n", text)
        self.assertIn("Junior Python Developer", text)
        self.assertIn("we will let you know", text.lower())
        self.assertNotIn("score", text.lower())
        self.assertNotIn("AI", text)
        self.assertEqual(len(self.outbox_files()), 2)  # .txt and .html

    def test_shortlisted_and_rejected_wording(self):
        email_service.notify_status_changed(self.app, self.application, "pending", "shortlisted")
        email_service.notify_status_changed(self.app, self.application, "shortlisted", "rejected")
        self.assertEqual([r["email_type"] for r in self.logs()], ["shortlisted", "rejected"])
        texts = self.outbox_texts()  # file order is not guaranteed, so find each by its status line
        shortlisted = next(t for t in texts if "Status: Shortlisted" in t)
        rejected = next(t for t in texts if "Status: Not selected" in t)
        joined = shortlisted + rejected
        self.assertIn("shortlisted", shortlisted.lower())
        self.assertIn("not selected", rejected.lower())
        self.assertNotIn("score", joined.lower())
        self.assertNotIn("AI", joined)
        self.assertNotIn("To: noman@example.com", joined)

    def test_no_email_for_hold_pending_or_repeat(self):
        for old, new in [("pending", "on_hold"), ("shortlisted", "pending"), ("pending", "pending"),
                         ("shortlisted", "shortlisted"), ("rejected", "rejected")]:
            self.assertFalse(email_service.notify_status_changed(self.app, self.application, old, new))
        self.assertEqual(self.logs(), [])
        self.assertEqual(self.outbox_files(), [])

    def test_at_most_once_per_type(self):
        steps = [("pending", "shortlisted"), ("shortlisted", "rejected"),
                 ("rejected", "shortlisted"), ("shortlisted", "rejected")]
        for old, new in steps:
            email_service.notify_status_changed(self.app, self.application, old, new)
        self.assertEqual([r["email_type"] for r in self.logs()], ["shortlisted", "rejected"])

    def test_auto_send_off_sends_nothing(self):
        self.app.config["EMAIL_AUTO_SEND"] = False
        self.assertFalse(email_service.notify_application_received(self.app, self.application))
        self.assertFalse(email_service.notify_status_changed(self.app, self.application, "pending", "shortlisted"))
        self.assertEqual(self.logs(), [])
        self.assertEqual(self.outbox_files(), [])

    def test_background_mode_starts_a_daemon_thread(self):
        self.app.config["EMAIL_RUN_SYNC"] = False
        with mock.patch.object(email_service.threading, "Thread") as thread_cls:
            self.assertTrue(email_service.notify_application_received(self.app, self.application))
        self.assertTrue(thread_cls.call_args.kwargs["daemon"])
        thread_cls.return_value.start.assert_called_once()
        self.assertEqual(self.logs(), [])  # the thread did not run (it was replaced)

    def test_status_of_reads_the_current_status(self):
        self.assertEqual(email_service.status_of(self.application), "pending")
        self.assertIsNone(email_service.status_of(99999))

    def test_unknown_application_sends_nothing_and_does_not_raise(self):
        email_service.notify_application_received(self.app, 99999)
        self.assertEqual(self.logs(), [])


class FailureTests(EmailCase):
    extra_config = {"EMAIL_BACKEND": "smtp", "MAIL_USERNAME": "sender@example.com",
                    "MAIL_APP_PASSWORD": PASSWORD}

    def setUp(self):
        super().setUp()
        self.use_fake_smtp()
        recruiter = self.add_user("Noman Tariq", "noman@example.com", "Recruiter")
        self.sara = self.add_user("Sara Malik", "sara@example.com")
        self.application = self.add_application(self.add_job(recruiter, "Junior Python Developer"), self.sara)

    def test_successful_smtp_send_uses_timeout_login_and_sender(self):
        email_service.notify_application_received(self.app, self.application)
        (smtp,) = FakeSMTP.instances
        self.assertEqual(smtp.timeout, 15)
        self.assertEqual(smtp.logged_in, "sender@example.com")
        self.assertIn("sender@example.com", str(smtp.sent[0]["From"]))
        self.assertEqual(str(smtp.sent[0]["To"]), "sara@example.com")
        self.assertEqual(self.logs()[0]["status"], "sent")

    def test_smtp_errors_log_a_safe_failed_row_and_never_raise(self):
        cases = [
            ("connect", smtplib.SMTPConnectError(421, ("down " + PASSWORD).encode())),
            ("login", smtplib.SMTPAuthenticationError(535, ("rejected " + PASSWORD).encode())),
            ("send", smtplib.SMTPException("boom " + PASSWORD)),
            ("send", TimeoutError("timed out " + PASSWORD)),
        ]
        for stage, error in cases:
            with self.subTest(error=type(error).__name__):
                FakeSMTP.fail_on, FakeSMTP.error = stage, error
                with self.assertLogs(level="DEBUG") as captured:
                    email_service.notify_application_received(self.app, self.application)
                row = self.logs()[-1]
                self.assertEqual(row["status"], "failed")
                self.assertTrue(row["error_message"])
                self.assertNotIn(PASSWORD, row["error_message"])
                self.assertNotIn(PASSWORD, "\n".join(captured.output))
        self.assertNotIn(PASSWORD, repr([tuple(r) for r in self.logs()]))

    def test_missing_credentials_do_not_crash(self):
        self.app.config["MAIL_APP_PASSWORD"] = ""
        with self.assertLogs(level="WARNING") as captured:
            email_service.notify_application_received(self.app, self.application)
        self.assertIn("email is not configured", "\n".join(captured.output))
        row = self.logs()[0]
        self.assertEqual((row["status"], row["error_message"]), ("failed", "email is not configured"))
        self.assertEqual(FakeSMTP.instances, [])

    def test_a_failed_attempt_does_not_block_a_later_send(self):
        FakeSMTP.fail_on, FakeSMTP.error = "send", smtplib.SMTPException("x")
        email_service.notify_application_received(self.app, self.application)
        FakeSMTP.fail_on = None
        email_service.notify_application_received(self.app, self.application)
        self.assertEqual([r["status"] for r in self.logs()], ["failed", "sent"])


class SafetyTests(EmailCase):
    def test_header_injection_is_stripped(self):
        msg = email_service.build_message("a@b.com", "Hi\r\nBcc: evil@x.com", "text", "<p>x</p>",
                                          "from@x.com", "Smart\r\nHire")
        self.assertIsNone(msg["Bcc"])
        self.assertFalse(any(line.lower().startswith(b"bcc:") for line in msg.as_bytes().splitlines()))
        with self.assertRaises(email_service.EmailError):
            email_service.build_message("a@b.com\r\nBcc: evil@x.com", "s", "t", None, "from@x.com", "n")

    def test_crlf_in_a_job_title_cannot_add_a_header(self):
        recruiter = self.add_user("R", "r@example.com", "Recruiter")
        sara = self.add_user("Sara", "sara@example.com")
        application = self.add_application(self.add_job(recruiter, "Dev\r\nBcc: evil@x.com"), sara)
        email_service.notify_application_received(self.app, application)
        self.assertNotRegex(self.logs()[0]["subject"], r"[\r\n]")
        (text,) = self.outbox_texts()
        self.assertFalse(any(line.startswith("Bcc:") for line in text.splitlines()))

    def test_bad_recipient_is_logged_as_failed(self):
        recruiter = self.add_user("R", "r@example.com", "Recruiter")
        bad = self.add_user("Bad", "a@b.com\r\nBcc: evil@x.com")
        application = self.add_application(self.add_job(recruiter, "Job"), bad)
        email_service.notify_application_received(self.app, application)
        row = self.logs()[0]
        self.assertEqual((row["status"], row["error_message"]), ("failed", "invalid recipient address"))
        self.assertEqual(self.outbox_files(), [])

    def test_html_escapes_user_text(self):
        _, text, html = email_service.render_email(
            "received", {"name": "<script>alert(1)</script>", "job_title": "Dev <b>x</b>"})
        self.assertNotIn("<script>", html)
        self.assertNotIn("<b>x</b>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("<script>", text)  # the text part is plain text, so it is not HTML

    def test_file_backend_writes_only_inside_the_outbox_with_generated_names(self):
        recruiter = self.add_user("R", "r@example.com", "Recruiter")
        sneaky = self.add_user("../../evil", "evil@example.com")
        application = self.add_application(self.add_job(recruiter, "..\\..\\job"), sneaky)
        email_service.notify_application_received(self.app, application)
        files = self.outbox_files()
        self.assertEqual(len(files), 2)
        for path in files:
            self.assertEqual(path.parent.resolve(), self.outbox.resolve())
            self.assertRegex(path.name, r"^\d{8}-\d{6}-[0-9a-f]{10}\.(txt|html)$")
        self.assertFalse((self.root / "evil").exists())
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if p.is_dir() and p.name != "uploads"), ["outbox"])


class DailySummaryTests(EmailCase):
    def setUp(self):
        super().setUp()
        r1 = self.add_user("Rec One", "r1@example.com", "Recruiter")
        r2 = self.add_user("Rec Two", "r2@example.com", "Recruiter")
        r3 = self.add_user("Rec Three", "r3@example.com", "Recruiter")
        self.r1, self.r2 = r1, r2
        alice, bob, cara, dan, eve = (self.add_user(n, f"{n.split()[0].lower()}@example.com")
                                      for n in ("Alice A", "Bob B", "Cara C", "Dan D", "Eve E"))
        j1, j2 = self.add_job(r1, "Python Dev"), self.add_job(r1, "Data Intern")
        j3, j4 = self.add_job(r2, "Web Dev"), self.add_job(r3, "Old Only")
        self.add_application(j1, alice, "2026-11-30 09:00:00", 90)
        self.add_application(j1, bob, "2026-11-30 08:00:00", 70)
        self.add_application(j1, cara, "2026-11-29 15:00:00", 50)
        self.add_application(j1, dan, "2026-11-29 11:59:59", 99)   # one second outside the window
        self.add_application(j1, eve, "2026-11-29 12:00:00", 40)   # exactly on the boundary: inside
        self.add_application(j2, alice, "2026-11-30 10:00:00", 80)
        self.add_application(j3, bob, "2026-11-30 07:00:00", 85)
        self.add_application(j4, cara, "2026-11-20 10:00:00", 95)  # old: Rec Three gets nothing

    def test_only_recruiters_with_new_applications_are_emailed(self):
        result = email_service.send_daily_summaries(24, now=NOW)
        self.assertEqual(tuple(result), (2, 2, 0))
        rows = self.logs()
        self.assertEqual({r["user_id"] for r in rows}, {self.r1, self.r2})
        self.assertTrue(all(r["application_id"] is None and r["email_type"] == "daily_summary"
                            and r["status"] == "sent" for r in rows))

    def test_counts_top_three_and_window(self):
        email_service.send_daily_summaries(24, now=NOW)
        text = self.text_for("r1@example.com")
        self.assertIn("5 new application(s)", text)   # four on Python Dev (boundary included) + one
        self.assertIn("Python Dev: 4", text)
        self.assertIn("Data Intern: 1", text)
        self.assertLess(text.index("90/100"), text.index("80/100"))
        self.assertLess(text.index("80/100"), text.index("70/100"))
        for absent in ("50/100", "40/100", "99/100", "85/100", "95/100"):
            self.assertNotIn(absent, text)

    def test_no_leakage_between_recruiters(self):
        email_service.send_daily_summaries(24, now=NOW)
        one, two = self.text_for("r1@example.com"), self.text_for("r2@example.com")
        self.assertNotIn("Web Dev", one)
        for absent in ("Python Dev", "Data Intern", "90/100", "Alice"):
            self.assertNotIn(absent, two)
        self.assertIn("Web Dev: 1", two)
        self.assertIn("85/100", two)
        self.assertEqual(len(self.outbox_texts()), 2)  # nothing for Rec Three

    def test_a_longer_window_includes_older_applications(self):
        result = email_service.send_daily_summaries(24 * 15, now=NOW)
        self.assertEqual(result.recruiters, 3)

    def test_failure_while_building_one_summary_does_not_stop_the_others(self):
        real, calls = email_service._summary_context, []

        def flaky(recruiter, cutoff, hours):
            calls.append(recruiter["user_id"])
            if len(calls) == 1:
                raise RuntimeError("boom")
            return real(recruiter, cutoff, hours)

        with mock.patch.object(email_service, "_summary_context", flaky):
            result = email_service.send_daily_summaries(24, now=NOW)
        self.assertEqual(tuple(result), (2, 1, 1))
        self.assertEqual(sorted(r["status"] for r in self.logs()), ["failed", "sent"])
        self.assertTrue(all(r["application_id"] is None for r in self.logs()))

    def test_failure_while_sending_one_summary_does_not_stop_the_others(self):
        real, calls = email_service.send_message, []

        def flaky(msg, config=None):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom " + PASSWORD)
            return real(msg, config)

        with mock.patch.object(email_service, "send_message", flaky):
            result = email_service.send_daily_summaries(24, now=NOW)
        self.assertEqual(tuple(result), (2, 1, 1))
        failed = [r for r in self.logs() if r["status"] == "failed"][0]
        self.assertNotIn(PASSWORD, failed["error_message"])


class SchedulerTests(EmailCase):
    class FakeScheduler:
        instances = []

        def __init__(self, timezone=None):
            self.timezone, self.jobs, self.started, self.stopped = timezone, [], 0, 0
            type(self).instances.append(self)

        def add_job(self, func, trigger, **kwargs):
            self.jobs.append((func, trigger, kwargs))

        def start(self):
            self.started += 1

        def shutdown(self, wait=True):
            self.stopped += 1

    def setUp(self):
        super().setUp()
        self.FakeScheduler.instances = []
        patcher = mock.patch.object(scheduler, "BackgroundScheduler", self.FakeScheduler)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(scheduler.shutdown_scheduler)
        scheduler.shutdown_scheduler()
        self.app.config.update(TESTING=False, SCHEDULER_ENABLED=True)

    def test_never_starts_in_testing(self):
        self.app.config["TESTING"] = True
        self.assertFalse(scheduler.start_scheduler(self.app))
        self.assertEqual(self.FakeScheduler.instances, [])

    def test_respects_scheduler_enabled(self):
        self.app.config["SCHEDULER_ENABLED"] = False
        self.assertFalse(scheduler.start_scheduler(self.app))
        self.assertEqual(self.FakeScheduler.instances, [])

    def test_starts_once_with_the_right_job(self):
        self.assertTrue(scheduler.start_scheduler(self.app))
        self.assertFalse(scheduler.start_scheduler(self.app))
        (fake,) = self.FakeScheduler.instances
        self.assertEqual(fake.started, 1)
        (func, trigger, kwargs), = fake.jobs
        self.assertEqual((func, trigger), (scheduler.run_daily_summary, "cron"))
        self.assertEqual((kwargs["hour"], kwargs["minute"], kwargs["coalesce"], kwargs["max_instances"]),
                         (8, 0, True, 1))
        self.assertGreater(kwargs["misfire_grace_time"], 0)

    def test_reloader_parent_does_not_start_but_the_child_does(self):
        self.app.debug = True
        with mock.patch.dict(os.environ):
            os.environ.pop("WERKZEUG_RUN_MAIN", None)
            self.assertFalse(scheduler.start_scheduler(self.app))
            os.environ["WERKZEUG_RUN_MAIN"] = "true"
            self.assertTrue(scheduler.start_scheduler(self.app))

    def test_the_job_respects_email_auto_send(self):
        self.app.config["EMAIL_AUTO_SEND"] = False
        with mock.patch.object(email_service, "send_daily_summaries") as send:
            scheduler.run_daily_summary(self.app)
        send.assert_not_called()


class CliTests(EmailCase):
    def test_send_daily_summary_command(self):
        recruiter = self.add_user("Rec", "rec@example.com", "Recruiter")
        sara = self.add_user("Sara", "sara@example.com")
        now_text = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        self.add_application(self.add_job(recruiter, "Job"), sara, now_text)
        result = self.app.test_cli_runner().invoke(args=["send-daily-summary", "--hours", "24"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("1 recruiter(s) emailed", result.output)
        self.assertEqual(self.logs()[0]["email_type"], "daily_summary")
        self.assertNotEqual(self.app.test_cli_runner().invoke(args=["send-daily-summary", "--hours", "0"]).exit_code, 0)

    def test_test_email_command_in_file_mode_writes_no_log_row(self):
        result = self.app.test_cli_runner().invoke(args=["test-email", "you@example.com"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("OK", result.output)
        self.assertEqual(self.logs(), [])
        self.assertIn("To: you@example.com\n", self.outbox_texts()[0])

    def test_test_email_command_reports_a_safe_reason(self):
        self.app.config.update(EMAIL_BACKEND="smtp", MAIL_USERNAME="", MAIL_APP_PASSWORD="")
        result = self.app.test_cli_runner().invoke(args=["test-email", "you@example.com"])
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("not configured", result.output)
        self.use_fake_smtp()
        self.app.config.update(MAIL_USERNAME="sender@example.com", MAIL_APP_PASSWORD=PASSWORD)
        FakeSMTP.fail_on, FakeSMTP.error = "login", smtplib.SMTPAuthenticationError(535, PASSWORD.encode())
        result = self.app.test_cli_runner().invoke(args=["test-email", "you@example.com"])
        self.assertNotEqual(result.exit_code, 0)
        self.assertNotIn(PASSWORD, result.output)
        self.assertEqual(self.logs(), [])


class MigrationTests(unittest.TestCase):
    def test_old_database_gets_error_message_and_keeps_its_rows(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            path = Path(tmp) / "old.db"
            with closing(sqlite3.connect(path)) as conn:
                conn.executescript("""
                    CREATE TABLE users (user_id INTEGER PRIMARY KEY AUTOINCREMENT, full_name TEXT NOT NULL,
                        email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, role TEXT NOT NULL,
                        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP);
                    CREATE TABLE email_logs (email_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER NOT NULL REFERENCES users (user_id), application_id INTEGER,
                        email_type TEXT NOT NULL, subject TEXT NOT NULL, status TEXT NOT NULL,
                        sent_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP);
                    INSERT INTO users (full_name, email, password_hash, role) VALUES ('Old', 'o@x.com', 'x', 'Recruiter');
                    INSERT INTO email_logs (user_id, email_type, subject, status) VALUES (1, 'daily_summary', 'old', 'sent');
                """)
                conn.commit()
            app = create_app("testing", test_config={"DATABASE": str(path), "UPLOAD_FOLDER": str(Path(tmp) / "up")})
            with app.app_context():
                db.init_db()  # a second run must be harmless
            with closing(sqlite3.connect(path)) as conn:
                columns = [row[1] for row in conn.execute("PRAGMA table_info(email_logs)")]
                self.assertEqual(columns.count("error_message"), 1)
                self.assertEqual(conn.execute("SELECT subject, error_message FROM email_logs").fetchall(),
                                 [("old", None)])


if __name__ == "__main__":
    unittest.main()
