"""Applying to a job (FR-03, second half): validate the resume, store it
safely, extract its text and create the application. No Flask request
objects in here. There is no AI in this step.

Order: validate -> duplicate check -> save file -> extract text -> insert
row. Once the file is on disk, any failure removes it again, so a rejected
or failed upload never leaves an orphan file or a half-made application.
"""
import logging
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from app.repositories import applications
from app.services import resume_parser
from app.utils import validators

log = logging.getLogger(__name__)

PREVIEW_CHARS = 1000
COPY_CHUNK = 64 * 1024

PROCESSING_LABELS = {
    "queued": "Waiting for analysis",
    "processing": "Analysis in progress",
    "done": "Analysis complete",
    "failed": "Analysis failed",
}


class AlreadyAppliedError(Exception):
    def __init__(self, application_id):
        super().__init__("already applied")
        self.application_id = application_id


class JobUnavailableError(Exception):
    """The job was closed or deleted before the application was saved."""


@dataclass(frozen=True)
class SubmitResult:
    application_id: int
    truncated: bool  # the resume text was cut because it is very long


def find_existing(job_id, applicant_id):
    return applications.get_for_applicant_job(job_id, applicant_id)


def submit_application(job_id, applicant_id, filename, stream, upload_folder, max_bytes):
    """Create an application from an uploaded resume.

    Raises validators.UploadError, resume_parser.ResumeParseError,
    AlreadyAppliedError or JobUnavailableError for expected problems (all
    but the last two carry a message safe to show). Anything unexpected
    propagates after the stored file has been cleaned up."""
    extension = validators.validate_resume_upload(filename, stream, max_bytes)

    existing = applications.get_for_applicant_job(job_id, applicant_id)
    if existing:
        raise AlreadyAppliedError(existing["application_id"])

    original_name = validators.sanitize_original_name(filename, extension)
    stored_name = uuid4().hex + extension
    path = Path(upload_folder) / stored_name

    _save_stream(stream, path)
    try:
        extraction = resume_parser.extract_text(path)
        try:
            application_id = applications.create_if_job_open(
                job_id, applicant_id, stored_name, original_name, extraction.text
            )
        except sqlite3.IntegrityError:
            # Two submits at once: the other one won the UNIQUE (job, applicant) race.
            existing = applications.get_for_applicant_job(job_id, applicant_id)
            if existing:
                raise AlreadyAppliedError(existing["application_id"]) from None
            raise
        if application_id is None:
            raise JobUnavailableError()
    except BaseException:
        _delete_quietly(path)
        raise
    return SubmitResult(application_id=application_id, truncated=extraction.truncated)


def _save_stream(stream, path):
    """Copy the upload to disk in chunks (never the whole file in memory).
    'xb' refuses to overwrite, so a uuid clash could not replace a resume."""
    stream.seek(0)
    try:
        with open(path, "xb") as out:
            shutil.copyfileobj(stream, out, COPY_CHUNK)
    except BaseException:
        _delete_quietly(path)
        raise


def _delete_quietly(path):
    try:
        Path(path).unlink(missing_ok=True)
    except OSError as exc:
        log.warning("Could not remove file %s: %s", Path(path).name, exc)


# --- reading ----------------------------------------------------------------

def list_for_applicant(applicant_id):
    return applications.list_for_applicant(applicant_id)


def get_for_applicant(application_id, applicant_id):
    """The applicant's own application with a short text preview, or None."""
    row = applications.get_for_applicant(application_id, applicant_id, PREVIEW_CHARS)
    if row is None:
        return None
    return {
        **dict(row),
        "text_preview": row["text_preview"] or "",
        "preview_truncated": (row["text_length"] or 0) > PREVIEW_CHARS,
        "download_name": download_name(row),
    }


def download_name(row):
    """Display and download name. Sanitised again here because the stored
    value is only as trustworthy as the database; rows from before step 3
    have no original name, so fall back to a generic one."""
    extension = Path(row["resume_path"] or "").suffix.lower()
    if extension not in validators.ALLOWED_EXTENSIONS:
        extension = ".pdf"
    return validators.sanitize_original_name(row["resume_original_name"] or "", extension)


def processing_label(processing_status):
    return PROCESSING_LABELS.get(processing_status, "Waiting for analysis")


def get_downloadable(application_id, user):
    """The application row if `user` may download its resume, else None.
    Allowed: the applicant who owns it, or the recruiter who owns the job."""
    row = applications.get_with_job_owner(application_id)
    if row is None:
        return None
    if user["role"] == "Applicant" and row["applicant_id"] == user["user_id"]:
        return row
    if user["role"] == "Recruiter" and row["recruiter_id"] == user["user_id"]:
        return row
    return None


def resolve_resume_file(upload_folder, stored_name):
    """Path of the stored resume if it is a plain file directly inside the
    upload folder, else None. Guards against a hostile stored value
    ('../x', an absolute path, a symlink pointing elsewhere)."""
    root = Path(upload_folder).resolve()
    try:
        candidate = (root / stored_name).resolve()
    except (OSError, ValueError):
        return None
    if candidate.parent != root or not candidate.is_file():
        return None
    return candidate
