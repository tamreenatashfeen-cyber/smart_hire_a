"""Application queries. Applicant-side functions take applicant_id so one
applicant can never read another's application (NFR-03). Reviewing
applications (recruiter pages) arrives in step 5."""
from app.db import get_db

_NEWEST_FIRST = "ORDER BY a.applied_at DESC, a.application_id DESC"


def count_for_job(job_id):
    row = get_db().execute(
        "SELECT COUNT(*) AS n FROM applications WHERE job_id = ?", (job_id,)
    ).fetchone()
    return row["n"]


def resume_paths_for_job(job_id):
    rows = get_db().execute(
        "SELECT resume_path FROM applications WHERE job_id = ?", (job_id,)
    ).fetchall()
    return [row["resume_path"] for row in rows]


def create_if_job_open(job_id, applicant_id, resume_path, resume_original_name, resume_text):
    """Insert a pending application, but only if the job is still open.

    Returns the new application_id, or None if the job is closed or gone
    (checked in the same statement, so closing the job mid-upload is safe).
    Raises sqlite3.IntegrityError if this applicant already applied.
    Status and processing_status take their schema defaults ('pending', 'queued').
    """
    db = get_db()
    try:
        cur = db.execute(
            "INSERT INTO applications "
            "(job_id, applicant_id, resume_path, resume_original_name, resume_text) "
            "SELECT ?, ?, ?, ?, ? "
            "WHERE EXISTS (SELECT 1 FROM jobs WHERE job_id = ? AND status = 'open')",
            (job_id, applicant_id, resume_path, resume_original_name, resume_text, job_id),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return cur.lastrowid if cur.rowcount == 1 else None


def get_for_applicant_job(job_id, applicant_id):
    return get_db().execute(
        "SELECT application_id FROM applications WHERE job_id = ? AND applicant_id = ?",
        (job_id, applicant_id),
    ).fetchone()


def list_for_applicant(applicant_id):
    # LEFT JOIN so an odd row without a job cannot crash the page.
    return get_db().execute(
        "SELECT a.application_id, a.job_id, a.status, a.processing_status, a.applied_at, "
        "       j.title AS job_title, j.status AS job_status "
        "FROM applications a LEFT JOIN jobs j ON j.job_id = a.job_id "
        "WHERE a.applicant_id = ? " + _NEWEST_FIRST,
        (applicant_id,),
    ).fetchall()


def get_for_applicant(application_id, applicant_id, preview_chars):
    """One of the applicant's own applications. Only the first
    `preview_chars` characters of the resume text are loaded."""
    return get_db().execute(
        "SELECT a.application_id, a.job_id, a.status, a.processing_status, a.applied_at, "
        "       a.resume_path, a.resume_original_name, "
        "       substr(a.resume_text, 1, ?) AS text_preview, "
        "       length(a.resume_text) AS text_length, "
        "       j.title AS job_title, j.status AS job_status "
        "FROM applications a LEFT JOIN jobs j ON j.job_id = a.job_id "
        "WHERE a.application_id = ? AND a.applicant_id = ?",
        (preview_chars, application_id, applicant_id),
    ).fetchone()


def get_with_job_owner(application_id):
    """Who may open this application's resume: the applicant, and the
    recruiter who owns the job. Used by the protected download."""
    return get_db().execute(
        "SELECT a.application_id, a.applicant_id, a.resume_path, a.resume_original_name, "
        "       j.recruiter_id "
        "FROM applications a JOIN jobs j ON j.job_id = a.job_id "
        "WHERE a.application_id = ?",
        (application_id,),
    ).fetchone()
