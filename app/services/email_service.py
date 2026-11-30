"""Email notifications (step 7) and the daily summary. No request objects in here.

Rules that matter:
- Sending can NEVER break the action that caused it (apply, status change): everything is caught.
- The password is used in exactly one place (the SMTP login). Error reasons are FIXED sentences
  chosen by exception type (safe_reason), never str(exception), so a server reply or a library
  message can never carry a secret into the log or into email_logs.
- Header values are stripped of CR/LF; user text is HTML-escaped by Jinja (the templates are .html).
- Message bodies are never stored; email_logs keeps who, which type, the subject, sent/failed.
- The AI is not involved. Emails go out only because an applicant applied or a recruiter clicked.

Same worker style as processing_service: daemon thread, own app context, a small worker limit,
or inline when EMAIL_RUN_SYNC is on. Nothing starts when EMAIL_AUTO_SEND is off.
Everything here that touches the database must run inside an app context.
"""
import logging
import re
import smtplib
import socket
import ssl
import threading
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path
from uuid import uuid4

from flask import current_app, render_template

from app.repositories import email_logs

log = logging.getLogger(__name__)

SEND_ON_STATUS = {"shortlisted": "shortlisted", "rejected": "rejected"}  # new status -> email type
MAX_EMAIL_WORKERS = 2
MAX_ERROR_CHARS = 200
TOP_SCORES_SHOWN = 3
NOT_CONFIGURED = "email is not configured"
DEFAULT_FROM_ADDRESS = "noreply@smarthire.local"
_DB_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
_ADDRESS_RE = re.compile(r"^[^@\s,;<>\"()\[\]\\]+@[^@\s,;<>\"()\[\]\\]+$")

SummaryResult = namedtuple("SummaryResult", "recruiters sent failed")


class EmailError(Exception):
    """An expected problem. `reason` is a fixed, safe sentence."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


# --- small safe helpers -------------------------------------------------------------------------

def clean_header(value, max_len=200):
    """One line, no CR/LF/NUL (header injection), collapsed spaces, limited length."""
    text = re.sub(r"[\r\n\x00]+", " ", str(value or ""))
    return " ".join(text.split())[:max_len]


def clean_address(value):
    """The address without CR/LF, or None when it is not a single plain address."""
    text = re.sub(r"[\r\n\x00]", "", str(value or "")).strip()
    return text if _ADDRESS_RE.match(text) else None


def safe_reason(exc):
    """A short fixed sentence for an exception. Never uses the exception's own text."""
    if isinstance(exc, EmailError):
        return exc.reason
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "mail login was rejected (check the username and app password)"
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "the mail server refused the recipient"
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return "the mail server refused the sender address"
    if isinstance(exc, (smtplib.SMTPConnectError, ConnectionError, socket.gaierror)):
        return "could not connect to the mail server"
    if isinstance(exc, TimeoutError):
        return "the mail server timed out"
    if isinstance(exc, ssl.SSLError):
        return "the secure (TLS) connection failed"
    if isinstance(exc, smtplib.SMTPException):
        return "the mail server reported an error"
    if isinstance(exc, OSError):
        return "a network or file error stopped the email"
    if isinstance(exc, ValueError):
        return "the message could not be built"
    return f"unexpected error ({type(exc).__name__})"


def _short(value, limit):
    return str(value or "").strip()[:limit]


# --- building -----------------------------------------------------------------------------------

def build_message(to_email, subject, text_body, html_body, from_address, from_name):
    """One multipart message (plain text, plus HTML when given). Raises EmailError for a bad
    recipient. Subject and names are made single-line, so nothing can add a header."""
    recipient = clean_address(to_email)
    if recipient is None:
        raise EmailError("invalid recipient address")
    msg = EmailMessage()
    msg["Subject"] = clean_header(subject)
    msg["From"] = formataddr((clean_header(from_name, 80), clean_address(from_address) or DEFAULT_FROM_ADDRESS))
    msg["To"] = recipient
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain="smarthire.local")
    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    return msg


_APPLICANT_TEXT = {
    "received": (
        "We received your application for {job}",
        "Hello {name},\n\nThank you for applying for {job}. We have received your application.\n\n"
        "Status: Application received.\n\nWe will let you know when there is an update.\n\nSmartHire",
    ),
    "shortlisted": (
        "Update on your application for {job}",
        "Hello {name},\n\nGood news about your application for {job}: the recruiter has shortlisted it.\n\n"
        "Status: Shortlisted.\n\nThe recruiter may contact you with the next steps.\n\nSmartHire",
    ),
    "rejected": (
        "Update on your application for {job}",
        "Hello {name},\n\nThank you for your interest in {job} and for the time you put into applying. "
        "After review, the recruiter has decided not to continue with your application for this role.\n\n"
        "Status: Not selected for this role.\n\nWe wish you every success.\n\nSmartHire",
    ),
}


def render_email(email_type, context):
    """Returns (subject, text_body, html_body). The HTML goes through Jinja, which escapes every
    value (name, job title). The text part is plain text, so nothing needs escaping there."""
    if email_type == "daily_summary":
        return _render_summary(context)
    spec = _APPLICANT_TEXT.get(email_type)
    if spec is None:
        raise EmailError("unknown email type")
    name = clean_header(context.get("name"), 100)   # one line, also in the body
    job = clean_header(context.get("job_title"), 150)
    subject_tpl, body_tpl = spec
    html = render_template(f"emails/{email_type}.html", name=name, job_title=job)
    return subject_tpl.format(job=job), body_tpl.format(name=name, job=job), html


def _render_summary(ctx):
    total, hours = ctx["total"], ctx["hours"]
    lines = [f"Hello {_short(ctx.get('name'), 100)},", "",
             f"SmartHire daily summary: {total} new application(s) in the last {hours} hours.", "",
             "New applications per job:"]
    for job in ctx["jobs"]:
        lines.append(f"- {job['title']}: {job['count']}  (ranked list: log in, My Jobs > View applicants, {job['path']})")
    lines += ["", "Top scores among the analysed new applications:"]
    if ctx["top"]:
        lines += [f"{i}. {row['name']} - {row['score']}/100" for i, row in enumerate(ctx["top"], 1)]
    else:
        lines.append("None of the new applications has been analysed yet.")
    lines += ["", "Scores are advice only. You decide who to shortlist.", "", "SmartHire"]
    html = render_template("emails/daily_summary.html", **ctx)
    return f"SmartHire daily summary: {total} new application(s)", "\n".join(lines), html


# --- sending ------------------------------------------------------------------------------------

def _sender(config):
    address = clean_address(config.get("MAIL_USERNAME")) or DEFAULT_FROM_ADDRESS
    return address, clean_header(config.get("MAIL_FROM_NAME") or "SmartHire", 80)


def send_message(msg, config=None):
    """Send through the chosen backend. Returns (ok, reason). Never raises, and `reason` is a
    fixed safe sentence."""
    config = config if config is not None else current_app.config
    try:
        backend = str(config.get("EMAIL_BACKEND") or "file").strip().lower()
        if backend == "smtp":
            _send_smtp(msg, config)
        elif backend == "file":
            _write_files(msg, config)
        else:
            raise EmailError("unknown EMAIL_BACKEND (use file or smtp)")
    except Exception as exc:
        reason = safe_reason(exc)
        log.warning("Email not sent: %s", reason)  # the reason only: never the exception text
        return False, reason
    return True, ""


def _send_smtp(msg, config):
    username = str(config.get("MAIL_USERNAME") or "").strip()
    password = str(config.get("MAIL_APP_PASSWORD") or "").replace(" ", "")
    if not username or not password:
        raise EmailError(NOT_CONFIGURED)
    host = config.get("MAIL_SERVER") or "smtp.gmail.com"
    port = int(config.get("MAIL_PORT") or 587)
    timeout = float(config.get("MAIL_TIMEOUT_SECONDS") or 15)
    context = ssl.create_default_context()
    if port == 465:  # implicit TLS
        client = smtplib.SMTP_SSL(host, port, timeout=timeout, context=context)
    else:
        client = smtplib.SMTP(host, port, timeout=timeout)
    with client as smtp:
        smtp.ehlo()
        if port != 465 and config.get("MAIL_USE_TLS", True):
            smtp.starttls(context=context)
            smtp.ehlo()
        smtp.login(username, password)
        smtp.send_message(msg)


def _write_files(msg, config):
    """File backend: <outbox>/<time>-<random>.txt and .html. The names are generated, so nothing
    from the recipient, subject or a user's text can reach a path."""
    outbox = Path(config.get("MAIL_OUTBOX_FOLDER") or "instance/outbox")
    outbox.mkdir(parents=True, exist_ok=True)
    root = outbox.resolve()
    stem = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:10]
    text_part = msg.get_body(preferencelist=("plain",))
    html_part = msg.get_body(preferencelist=("html",))
    header = f"To: {msg['To']}\nFrom: {msg['From']}\nSubject: {msg['Subject']}\n\n"
    files = [(".txt", header + (text_part.get_content() if text_part is not None else ""))]
    if html_part is not None:
        files.append((".html", html_part.get_content()))
    for suffix, content in files:
        target = root / (stem + suffix)
        if target.parent != root:  # cannot happen with generated names; kept as a guard
            raise EmailError("invalid outbox path")
        with open(target, "x", encoding="utf-8", newline="\n") as handle:
            handle.write(content)


def send_test_email(to_email):
    """For the test-email command: one plain message through the configured backend, no log row.
    Returns (ok, reason)."""
    try:
        config = current_app.config
        address, name = _sender(config)
        msg = build_message(to_email, "SmartHire test email",
                            "This is a test message from SmartHire. If you can read it, email works.",
                            None, address, name)
        return send_message(msg, config)
    except Exception as exc:
        return False, safe_reason(exc)


def _record(user_id, application_id, email_type, subject, ok, reason):
    try:
        email_logs.add(user_id, application_id, email_type, clean_header(subject),
                       "sent" if ok else "failed",
                       None if ok else (reason or "unknown error")[:MAX_ERROR_CHARS])
    except Exception as exc:
        log.error("Could not write email_logs row type=%s reason=%s", email_type, type(exc).__name__)


def deliver(email_type, user_id, application_id, to_email, context):
    """Render, build, send and log ONE email. Never raises. Returns True when it was sent."""
    subject, ok, reason = f"SmartHire {email_type}", False, ""
    try:
        subject, text_body, html_body = render_email(email_type, context)
        config = current_app.config
        address, name = _sender(config)
        msg = build_message(to_email, subject, text_body, html_body, address, name)
        ok, reason = send_message(msg, config)
    except Exception as exc:
        reason = safe_reason(exc)
        log.warning("Email not sent: %s", reason)
    _record(user_id, application_id, email_type, subject, ok, reason)
    return ok


# --- applicant emails (background) ----------------------------------------------------------------

_slots_lock = threading.Lock()


def _slots(app):
    with _slots_lock:
        semaphore = app.extensions.get("smarthire_email_slots")
        if semaphore is None:
            semaphore = threading.Semaphore(MAX_EMAIL_WORKERS)
            app.extensions["smarthire_email_slots"] = semaphore
        return semaphore


def send_application_email(email_type, application_id):
    """Inside an app context. One applicant email, at most once per type per application (an
    earlier SENT row blocks it; an earlier failed attempt does not). Returns True when sent."""
    row = email_logs.get_application_context(application_id)
    if row is None or email_logs.has_sent(application_id, email_type):
        return False
    return deliver(email_type, row["applicant_id"], application_id, row["applicant_email"],
                   {"name": row["applicant_name"], "job_title": row["job_title"]})


def _work(app, email_type, application_id):
    with _slots(app):
        try:
            with app.app_context():
                send_application_email(email_type, application_id)
        except Exception as exc:
            log.error("Email worker problem type=%s application=%s reason=%s",
                      email_type, application_id, type(exc).__name__)


def _dispatch(app, email_type, application_id):
    """Start the work (thread, or inline when EMAIL_RUN_SYNC). Never raises."""
    try:
        if not app.config.get("EMAIL_AUTO_SEND", True):
            return False
        if app.config.get("EMAIL_RUN_SYNC", False):
            _work(app, email_type, application_id)
            return True
        thread = threading.Thread(target=_work, args=(app, email_type, application_id),
                                  name=f"email-{email_type}-{application_id}", daemon=True)
        thread.start()
        return True
    except Exception as exc:
        log.error("Could not start email work type=%s application=%s reason=%s",
                  email_type, application_id, type(exc).__name__)
        return False


def notify_application_received(app, application_id):
    """Call after the application is committed. `app` is the real app object."""
    return _dispatch(app, "received", application_id)


def notify_status_changed(app, application_id, old_status, new_status):
    """Call after the recruiter's click was saved. Emails only when the status CHANGED to
    shortlisted or rejected; on_hold and pending send nothing."""
    if new_status == old_status or new_status not in SEND_ON_STATUS:
        return False
    return _dispatch(app, SEND_ON_STATUS[new_status], application_id)


# --- daily summary --------------------------------------------------------------------------------

def _summary_context(recruiter, cutoff, hours):
    jobs = email_logs.new_counts_per_job(recruiter["user_id"], cutoff)
    top = email_logs.top_scores(recruiter["user_id"], cutoff, TOP_SCORES_SHOWN)
    return {
        "name": recruiter["full_name"],
        "hours": hours,
        "total": sum(job["new_count"] for job in jobs),
        "jobs": [{"title": job["title"], "count": job["new_count"],
                  "path": f"/recruiter/jobs/{job['job_id']}/applicants"} for job in jobs],
        "top": [{"name": row["applicant_name"], "score": row["match_score"]} for row in top],
    }


def send_daily_summaries(since_hours=24, now=None):
    """Inside an app context. One email per recruiter who has at least one NEW application on
    their OWN jobs in the window (applied_at >= now - since_hours). One recruiter failing never
    stops the others. Returns SummaryResult(recruiters, sent, failed)."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    hours = max(1, int(since_hours))
    cutoff = (now.astimezone(timezone.utc) - timedelta(hours=hours)).strftime(_DB_TIME_FORMAT)
    recruiters = email_logs.recruiters_with_new_applications(cutoff)
    sent = failed = 0
    for recruiter in recruiters:
        try:
            context = _summary_context(recruiter, cutoff, hours)
            ok = deliver("daily_summary", recruiter["user_id"], None, recruiter["email"], context)
        except Exception as exc:
            log.error("Daily summary failed for one recruiter reason=%s", type(exc).__name__)
            _record(recruiter["user_id"], None, "daily_summary", "SmartHire daily summary",
                    False, safe_reason(exc))
            ok = False
        sent += 1 if ok else 0
        failed += 0 if ok else 1
    return SummaryResult(len(recruiters), sent, failed)


def status_of(application_id):
    """The application's current status (or None). The recruiter route reads it BEFORE saving a
    decision, so it can tell whether the status really changed. Never raises."""
    try:
        row = email_logs.get_application_context(application_id)
        return row["status"] if row else None
    except Exception as exc:
        log.error("Could not read status application=%s reason=%s", application_id, type(exc).__name__)
        return None
