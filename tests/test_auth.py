import re
import time
import unittest

from tests.base import AppTestCase
from app.db import connect


class RegistrationTests(AppTestCase):
    def test_register_applicant_lands_on_applicant_home(self):
        r = self.register(role="Applicant")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith("/applicant/jobs"))

    def test_register_recruiter_lands_on_recruiter_home(self):
        r = self.register(email="rec@example.com", role="Recruiter")
        self.assertTrue(r.headers["Location"].endswith("/recruiter/dashboard"))

    def test_password_is_stored_hashed_only(self):
        self.register(password="password123")
        db = connect(self.app.config["DATABASE"])
        stored = db.execute("SELECT password_hash FROM users").fetchone()[0]
        db.close()
        self.assertNotIn("password123", stored)
        self.assertTrue(stored.startswith(("scrypt:", "pbkdf2:")))

    def test_two_users_same_password_get_different_hashes(self):
        self.register(email="a@example.com")
        self.client.post("/logout")
        self.register(email="b@example.com")
        db = connect(self.app.config["DATABASE"])
        hashes = [r[0] for r in db.execute("SELECT password_hash FROM users")]
        db.close()
        self.assertEqual(len(set(hashes)), 2)  # salted

    def test_duplicate_email_rejected_case_insensitively(self):
        self.register(email="dup@example.com")
        self.client.post("/logout")
        r = self.register(email="DUP@example.com")
        self.assertEqual(r.status_code, 400)
        self.assertIn("already exists", r.get_data(as_text=True))

    def test_validation_errors(self):
        cases = [
            (dict(email="not-an-email"), "valid email"),
            (dict(password="short", confirm="short"), "at least 8"),
            (dict(confirm="different123"), "do not match"),
            (dict(name="A"), "full name"),
            (dict(role="Admin"), "Applicant or Recruiter"),
        ]
        for kwargs, text in cases:
            with self.subTest(kwargs=kwargs):
                r = self.register(**kwargs)
                self.assertEqual(r.status_code, 400)
                self.assertIn(text.lower(), r.get_data(as_text=True).lower())

    def test_form_keeps_values_but_never_the_password(self):
        r = self.register(name="Keep Me", email="keep@example.com", confirm="nope-nope")
        html = r.get_data(as_text=True)
        self.assertIn("Keep Me", html)
        self.assertIn("keep@example.com", html)
        self.assertNotIn("password123", html)

    def test_role_query_preselects_card(self):
        html = self.client.get("/register?role=Recruiter").get_data(as_text=True)
        self.assertRegex(html, r'value="Recruiter"\s+checked')
        html = self.client.get("/register?role=Bogus").get_data(as_text=True)
        self.assertRegex(html, r'value="Applicant"\s+checked')


class LoginTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.register(email="user@example.com", role="Applicant")
        self.client.post("/logout")

    def test_login_success_redirects_to_role_home(self):
        r = self.login()
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith("/applicant/jobs"))

    def test_login_is_case_insensitive_on_email(self):
        self.assertEqual(self.login(email="USER@Example.com").status_code, 302)

    def test_wrong_password_and_unknown_email_give_same_message(self):
        a = self.login(password="wrongpass1")
        b = self.login(email="nobody@example.com")
        for r in (a, b):
            self.assertEqual(r.status_code, 401)
            self.assertIn("Invalid email or password", r.get_data(as_text=True))

    def test_logout_ends_session(self):
        self.login()
        self.assertEqual(self.client.get("/applicant/jobs").status_code, 200)
        self.client.post("/logout")
        r = self.client.get("/applicant/jobs")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])

    def test_logout_rejects_get(self):
        self.login()
        self.assertEqual(self.client.get("/logout").status_code, 405)

    def test_next_redirect_is_followed_when_safe(self):
        r = self.login(extra={"next": "/applicant/jobs"})
        self.assertTrue(r.headers["Location"].endswith("/applicant/jobs"))

    def test_next_redirect_blocks_other_sites(self):
        for bad in ("https://evil.example", "//evil.example", "/\\evil.example", "javascript:alert(1)"):
            with self.subTest(next=bad):
                r = self.login(extra={"next": bad})
                self.assertNotIn("evil", r.headers["Location"])
                self.assertTrue(r.headers["Location"].endswith("/applicant/jobs"))

    def test_logged_in_user_is_redirected_away_from_login(self):
        self.login()
        r = self.client.get("/login")
        self.assertEqual(r.status_code, 302)

    def test_session_expires_after_inactivity(self):
        from datetime import timedelta
        self.app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(seconds=1)
        self.login()
        self.assertEqual(self.client.get("/applicant/jobs").status_code, 200)
        time.sleep(2.3)  # timestamps have 1 s granularity
        r = self.client.get("/applicant/jobs")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])


class AccessControlTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.register(email="rec@example.com", role="Recruiter")
        self.client.post("/logout")
        self.register(email="app@example.com", role="Applicant")
        self.client.post("/logout")

    def test_anonymous_is_sent_to_login_with_next(self):
        for path in ("/recruiter/dashboard", "/applicant/jobs"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 302)
            self.assertIn("/login?next=", r.headers["Location"])

    def test_applicant_cannot_open_recruiter_pages(self):
        self.login("app@example.com")
        self.assertEqual(self.client.get("/recruiter/dashboard").status_code, 403)
        self.assertEqual(self.client.get("/applicant/jobs").status_code, 200)

    def test_recruiter_cannot_open_applicant_pages(self):
        self.login("rec@example.com")
        self.assertEqual(self.client.get("/applicant/jobs").status_code, 403)
        self.assertEqual(self.client.get("/recruiter/dashboard").status_code, 200)

    def test_any_new_route_in_a_role_blueprint_is_protected(self):
        # Guard attached at blueprint level, so routes added later inherit it.
        from app.blueprints.recruiter import bp
        self.assertTrue(bp.before_request_funcs.get(None))

    def test_root_redirects_by_role(self):
        self.assertTrue(self.client.get("/").headers["Location"].endswith("/login"))
        self.login("rec@example.com")
        self.assertTrue(self.client.get("/").headers["Location"].endswith("/recruiter/dashboard"))

    def test_user_input_is_escaped_in_pages(self):
        self.client.post("/logout")
        self.register(name="<script>alert(1)</script>", email="xss@example.com")
        html = self.client.get("/applicant/jobs").get_data(as_text=True)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)

    def test_error_pages_render(self):
        r = self.client.get("/does-not-exist")
        self.assertEqual(r.status_code, 404)
        self.assertIn("Page not found", r.get_data(as_text=True))
        self.login("app@example.com")
        r = self.client.get("/recruiter/dashboard")
        self.assertIn("Access denied", r.get_data(as_text=True))

    def test_security_headers_are_present(self):
        r = self.client.get("/")
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")
        self.assertIn("strict-origin-when-cross-origin", r.headers["Referrer-Policy"])
        self.assertIn("default-src 'self'", r.headers["Content-Security-Policy"])
        self.assertIn("geolocation=()", r.headers["Permissions-Policy"])


class CsrfTests(AppTestCase):
    csrf = True

    def test_post_without_token_is_rejected(self):
        r = self.client.post("/login", data={"email": "a@b.com", "password": "x"})
        self.assertEqual(r.status_code, 400)

    def test_post_with_wrong_token_is_rejected(self):
        self.client.get("/login")
        r = self.client.post("/login", data={"email": "a@b.com", "password": "x", "csrf_token": "forged"})
        self.assertEqual(r.status_code, 400)

    def test_full_flow_with_valid_tokens(self):
        r = self.register(email="csrf@example.com")
        self.assertEqual(r.status_code, 302)
        html = self.client.get("/applicant/jobs").get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        # logout works with the token and fails without it
        self.assertEqual(self.client.post("/logout").status_code, 400)
        self.assertEqual(self.client.post("/logout", data={"csrf_token": token}).status_code, 302)

    def test_token_changes_after_login(self):
        before = self.token("/register")
        self.register(email="rot@example.com")
        self.client.post("/logout", data={"csrf_token": self.token("/applicant/jobs")})
        self.assertNotEqual(before, self.token("/login"))


class SeedTests(AppTestCase):
    def test_seed_command_adds_demo_users_once(self):
        runner = self.app.test_cli_runner()
        first = runner.invoke(args=["seed-demo"])
        self.assertIn("Added 5 demo account(s)", first.output)
        second = runner.invoke(args=["seed-demo"])
        self.assertIn("Added 0 demo account(s)", second.output)
        r = self.login("noman.tariq@example.com", "SmartHire#2026")
        self.assertTrue(r.headers["Location"].endswith("/recruiter/dashboard"))


if __name__ == "__main__":
    unittest.main()
