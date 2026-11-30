"""Application queries. Applicant-side functions take applicant_id so one
applicant can never read another's application (NFR-03). Reviewing
applications (recruiter pages) arrives in step 5.

Step 4 adds the AI work here too: claiming an application for analysis, saving
the result in one transaction, and reading it back. The AI never touches
`applications.status` (the recruiter's decision); only `processing_status` changes."""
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


def _recruiter_applicant_query(recruiter_id, job_id, status, search, min_score=None):
    joins = (
        " FROM applications a "
        "JOIN jobs j ON j.job_id = a.job_id "
        "JOIN users u ON u.user_id = a.applicant_id "
        "LEFT JOIN parsed_resumes p ON p.application_id = a.application_id "
        "LEFT JOIN match_results m ON m.application_id = a.application_id "
    )
    conditions = ["j.recruiter_id = ?"]
    params = [recruiter_id]
    if job_id is not None:
        conditions.append("a.job_id = ?")
        params.append(job_id)
    if status:
        conditions.append("a.status = ?")
        params.append(status)
    if search:
        conditions.append(
            "(u.full_name LIKE ? OR p.full_name LIKE ? OR u.email LIKE ? OR j.title LIKE ?)"
        )
        term = f"%{search}%"
        params.extend([term, term, term, term])
    if min_score is not None:
        conditions.append(
            "a.processing_status = 'done' AND m.match_score IS NOT NULL AND m.match_score >= ?"
        )
        params.append(min_score)
    return joins, " WHERE " + " AND ".join(conditions), params


def count_for_recruiter(recruiter_id, job_id=None, status=None, search="", min_score=None):
    joins, where, params = _recruiter_applicant_query(
        recruiter_id, job_id, status, search, min_score
    )
    row = get_db().execute("SELECT COUNT(a.application_id)" + joins + where, params).fetchone()
    return row[0]


def list_for_recruiter(
    recruiter_id, job_id=None, status=None, search="", sort="newest", limit=25, offset=0,
    min_score=None,
):
    order_by = {
        "newest": "a.applied_at DESC, a.application_id DESC",
        "oldest": "a.applied_at ASC, a.application_id ASC",
        "score_desc": (
            "CASE WHEN a.processing_status = 'done' AND m.match_score IS NOT NULL "
            "THEN 0 ELSE 1 END, m.match_score DESC, a.applied_at DESC, a.application_id DESC"
        ),
        "score_asc": (
            "CASE WHEN a.processing_status = 'done' AND m.match_score IS NOT NULL "
            "THEN 0 ELSE 1 END, m.match_score ASC, a.applied_at DESC, a.application_id DESC"
        ),
    }.get(sort, "a.applied_at DESC, a.application_id DESC")
    joins, where, params = _recruiter_applicant_query(
        recruiter_id, job_id, status, search, min_score
    )
    return get_db().execute(
        "SELECT a.application_id, a.job_id, a.status, a.processing_status, a.applied_at, "
        "       j.title AS job_title, u.full_name AS account_name, u.email AS account_email, "
        "       p.full_name AS parsed_name, p.experience_years, m.match_score "
        + joins + where
        + f" ORDER BY {order_by} LIMIT ? OFFSET ?",
        (*params, limit, offset),
    ).fetchall()


def recruiter_report_summary(recruiter_id, job_id=None, status=None, min_score=None):
    joins, where, params = _recruiter_applicant_query(
        recruiter_id, job_id, status, "", min_score
    )
    return get_db().execute(
        "SELECT COUNT(a.application_id) AS applicants, "
        "       COALESCE(SUM(CASE WHEN a.processing_status = 'done' "
        "           AND m.match_score IS NOT NULL THEN 1 ELSE 0 END), 0) AS analysed, "
        "       AVG(CASE WHEN a.processing_status = 'done' "
        "           AND m.match_score IS NOT NULL THEN m.match_score END) AS average_score, "
        "       COALESCE(SUM(CASE WHEN a.status = 'shortlisted' THEN 1 ELSE 0 END), 0) "
        "           AS shortlisted "
        + joins + where,
        params,
    ).fetchone()


def list_for_applicant(applicant_id):
    # LEFT JOIN so an odd row without a job cannot crash the page.
    return get_db().execute(
        "SELECT a.application_id, a.job_id, a.status, a.processing_status, a.applied_at, "
        "       j.title AS job_title, j.status AS job_status, m.match_score "
        "FROM applications a LEFT JOIN jobs j ON j.job_id = a.job_id "
        "LEFT JOIN match_results m ON m.application_id = a.application_id "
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


# --- AI analysis (step 4) ---------------------------------------------------------------------

def get_for_processing(application_id):
    """What the AI needs: the resume text and the job's details. LEFT JOIN so a row whose job
    is gone comes back with empty job_* columns (the service then fails it cleanly)."""
    return get_db().execute(
        "SELECT a.application_id, a.processing_status, a.resume_text, "
        "       j.title AS job_title, j.description AS job_description, "
        "       j.required_skills AS job_required_skills, j.min_experience AS job_min_experience "
        "FROM applications a LEFT JOIN jobs j ON j.job_id = a.job_id "
        "WHERE a.application_id = ?",
        (application_id,),
    ).fetchone()


def get_processing_state(application_id, applicant_id):
    """(processing_status, applied_at) of the applicant's own application, else None."""
    return get_db().execute(
        "SELECT processing_status, applied_at FROM applications "
        "WHERE application_id = ? AND applicant_id = ?",
        (application_id, applicant_id),
    ).fetchone()


def _change_processing_status(application_id, new_status, only_from):
    """One conditional UPDATE: the row changes only if it is still in `only_from`.
    Returns True when this call changed it (so two callers can never both win)."""
    db = get_db()
    marks = ", ".join("?" for _ in only_from)  # only_from holds constants from this module
    try:
        cur = db.execute(
            f"UPDATE applications SET processing_status = ? "
            f"WHERE application_id = ? AND processing_status IN ({marks})",
            (new_status, application_id, *only_from),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return cur.rowcount == 1


def claim_for_processing(application_id):
    """queued -> processing, atomically. True for exactly one caller."""
    return _change_processing_status(application_id, "processing", ("queued",))


def requeue_failed(application_id):
    """failed -> queued, atomically ("Try again"). True for exactly one caller."""
    return _change_processing_status(application_id, "queued", ("failed",))


def mark_failed(application_id):
    """processing -> failed. A row in any other state is left alone."""
    return _change_processing_status(application_id, "failed", ("processing",))


def recover_interrupted():
    """Rows left in 'processing' (the server stopped mid-analysis) become 'failed', so the
    applicant sees "Try again". Returns how many rows changed."""
    db = get_db()
    try:
        cur = db.execute(
            "UPDATE applications SET processing_status = 'failed' WHERE processing_status = 'processing'"
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return cur.rowcount


_PARSED_UPSERT = (
    "INSERT INTO parsed_resumes (application_id, full_name, contact, skills, education, experience, "
    "                            experience_years, projects, ai_provider) "
    "VALUES (:application_id, :full_name, :contact, :skills, :education, :experience, "
    "        :experience_years, :projects, :ai_provider) "
    "ON CONFLICT(application_id) DO UPDATE SET "
    "  full_name = excluded.full_name, contact = excluded.contact, skills = excluded.skills, "
    "  education = excluded.education, experience = excluded.experience, "
    "  experience_years = excluded.experience_years, projects = excluded.projects, "
    "  ai_provider = excluded.ai_provider"
)

_MATCH_UPSERT = (
    "INSERT INTO match_results (application_id, match_score, strengths, missing_skills, explanation, "
    "                          ai_provider, scored_at) "
    "VALUES (:application_id, :match_score, :strengths, :missing_skills, :explanation, "
    "        :ai_provider, CURRENT_TIMESTAMP) "
    "ON CONFLICT(application_id) DO UPDATE SET "
    "  match_score = excluded.match_score, strengths = excluded.strengths, "
    "  missing_skills = excluded.missing_skills, explanation = excluded.explanation, "
    "  ai_provider = excluded.ai_provider, scored_at = CURRENT_TIMESTAMP"
)


def save_analysis(application_id, parsed, match, ai_provider):
    """Save parsed resume + match result + processing_status='done' in ONE transaction.

    `parsed` and `match` are dicts whose list fields are already JSON text. Upserts, so a
    second analysis replaces the first. The row must be 'processing' (normal) or 'failed'
    (startup recovery marked a run failed while it was still going); in any other state
    nothing is written and False is returned. Any error rolls everything back and is raised."""
    db = get_db()
    try:
        cur = db.execute(
            "UPDATE applications SET processing_status = 'done' "
            "WHERE application_id = ? AND processing_status IN ('processing', 'failed')",
            (application_id,),
        )
        if cur.rowcount != 1:
            db.rollback()
            return False
        db.execute(_PARSED_UPSERT, {**parsed, "application_id": application_id, "ai_provider": ai_provider})
        db.execute(_MATCH_UPSERT, {**match, "application_id": application_id, "ai_provider": ai_provider})
        db.commit()
    except Exception:
        db.rollback()
        raise
    return True


def get_result_for_applicant(application_id, applicant_id):
    """Parsed resume and match result of the applicant's own application (None if it is not
    theirs). Result columns are NULL when there is no result yet."""
    return get_db().execute(
        "SELECT p.full_name, p.contact, p.skills, p.education, p.experience, p.experience_years, "
        "       p.projects, m.match_score, m.strengths, m.missing_skills, m.explanation, "
        "       COALESCE(m.ai_provider, p.ai_provider) AS ai_provider "
        "FROM applications a "
        "LEFT JOIN parsed_resumes p ON p.application_id = a.application_id "
        "LEFT JOIN match_results m ON m.application_id = a.application_id "
        "WHERE a.application_id = ? AND a.applicant_id = ?",
        (application_id, applicant_id),
    ).fetchone()
