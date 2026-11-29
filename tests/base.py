import os
import re
import shutil
import tempfile
import unittest

from app import create_app


class AppTestCase(unittest.TestCase):
    csrf = False

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.app = create_app(
            "testing",
            {
                "DATABASE": os.path.join(self.tmp, "test.db"),
                "UPLOAD_FOLDER": os.path.join(self.tmp, "uploads"),
                "CSRF_ENABLED": self.csrf,
            },
        )
        self.client = self.app.test_client()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # helpers
    def token(self, path="/login"):
        html = self.client.get(path).get_data(as_text=True)
        return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)

    def register(self, name="Test User", email="user@example.com", role="Applicant",
                 password="password123", confirm=None, follow=False):
        data = {"full_name": name, "email": email, "role": role,
                "password": password, "confirm": password if confirm is None else confirm}
        if self.csrf:
            data["csrf_token"] = self.token("/register")
        return self.client.post("/register", data=data, follow_redirects=follow)

    def login(self, email="user@example.com", password="password123", extra=None):
        data = {"email": email, "password": password, **(extra or {})}
        if self.csrf:
            data["csrf_token"] = self.token("/login")
        return self.client.post("/login", data=data)
