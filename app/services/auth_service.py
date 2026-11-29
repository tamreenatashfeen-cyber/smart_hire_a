"""Registration and login rules (FR-01, NFR-02)."""
import re
import sqlite3

from werkzeug.security import check_password_hash, generate_password_hash

from app.repositories import users

ROLES = ("Applicant", "Recruiter")
MIN_PASSWORD = 8
MAX_PASSWORD = 128
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Checked when the email is unknown, so a failed login takes about the same
# time whether or not the account exists.
_DUMMY_HASH = generate_password_hash("not-a-real-password")


def normalize_email(email):
    return (email or "").strip().lower()


def validate_registration(full_name, email, password, confirm, role):
    errors = {}
    if not 2 <= len(full_name) <= 100:
        errors["full_name"] = "Enter your full name (2 to 100 characters)."
    if len(email) > 254 or not _EMAIL_RE.match(email):
        errors["email"] = "Enter a valid email address."
    if len(password) < MIN_PASSWORD:
        errors["password"] = f"Use at least {MIN_PASSWORD} characters."
    elif len(password) > MAX_PASSWORD:
        errors["password"] = f"Use at most {MAX_PASSWORD} characters."
    elif password != confirm:
        errors["confirm"] = "The two passwords do not match."
    if role not in ROLES:
        errors["role"] = "Choose Applicant or Recruiter."
    return errors


def register(full_name, email, password, confirm, role):
    """Create an account. Returns (user_row, errors)."""
    full_name = " ".join((full_name or "").split())
    email = normalize_email(email)
    password = password or ""
    errors = validate_registration(full_name, email, password, confirm or "", role)
    if errors:
        return None, errors
    if users.get_by_email(email):
        return None, {"email": "An account with this email already exists."}
    try:
        user_id = users.create(full_name, email, generate_password_hash(password), role)
    except sqlite3.IntegrityError:  # two sign-ups with the same email at once
        return None, {"email": "An account with this email already exists."}
    return users.get_by_id(user_id), {}


def authenticate(email, password):
    """Return the user row if the credentials are right, otherwise None."""
    user = users.get_by_email(normalize_email(email))
    stored = user["password_hash"] if user else _DUMMY_HASH
    ok = check_password_hash(stored, password or "")
    return user if (user and ok) else None
