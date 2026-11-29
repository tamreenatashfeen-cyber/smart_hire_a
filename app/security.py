"""Sessions, CSRF protection and role-based access (NFR-02, NFR-03, NFR-04)."""
import hmac
import secrets
from functools import wraps
from urllib.parse import urlsplit

from flask import abort, current_app, flash, g, redirect, request, session, url_for

from app.repositories import users

ROLE_HOME = {
    "Recruiter": "recruiter.dashboard",
    "Applicant": "applicant.jobs",
}


# --- session / current user -------------------------------------------------

def login_user(user):
    """Start a fresh session for the user (clearing the old one prevents
    session fixation)."""
    session.clear()
    session["user_id"] = user["user_id"]
    session.permanent = True  # enables the inactivity timeout
    session["csrf_token"] = secrets.token_urlsafe(32)


def logout_user():
    session.clear()


def load_current_user():
    g.user = None
    user_id = session.get("user_id")
    if user_id is not None:
        g.user = users.get_by_id(user_id)
        if g.user is None:  # account no longer exists
            session.clear()


def home_url(user):
    return url_for(ROLE_HOME[user["role"]])


def safe_next_url(target):
    """Accept only same-site relative paths, to prevent open redirects."""
    if not target or not target.startswith("/") or target.startswith("//"):
        return None
    if "\\" in target:
        return None
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return None
    return target


# --- access control ---------------------------------------------------------

def require_role(*roles):
    """Return a before_request handler that only lets the given roles in.
    Attaching it to a blueprint protects every route in that blueprint,
    including ones added later."""

    def check():
        if g.user is None:
            flash("Please log in to continue.", "info")
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
        if g.user["role"] not in roles:
            abort(403)

    return check


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            flash("Please log in to continue.", "info")
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)

    return wrapped


# --- CSRF -------------------------------------------------------------------

def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


def _check_csrf():
    if not current_app.config.get("CSRF_ENABLED", True):
        return
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
    expected = session.get("csrf_token", "")
    if not expected or not hmac.compare_digest(sent, expected):
        abort(400, description="Your session expired or the form was invalid. Reload the page and try again.")


def init_app(app):
    app.before_request(load_current_user)
    app.before_request(_check_csrf)
    app.jinja_env.globals["csrf_token"] = csrf_token
