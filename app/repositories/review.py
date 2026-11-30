"""Recruiter review queries (step 5): the ranked list, one application's full analysis,
and the recruiter's decision. Every function is scoped to the recruiter (through
jobs.recruiter_id) or to a job the caller has already proved to be theirs.
All values travel as bound parameters. The only text joined into SQL below are fixed
fragments written in this file."""
from app.db import get_db
from app.repositories.jobs import escape_like

# "Analysed" = the AI finished and a score exists. Everything else (queued, processing,
# failed) is unanalysed, even if an older score is still stored from an earlier run.
_ANALYSED = "(a.processing_status = 'done' AND m.match_score IS NOT NULL)"

_FROM = (
    "FROM applications a "
    "JOIN users u ON u.user_id = a.applicant_id "
    "LEFT JOIN parsed_resumes p ON p.application_id = a.application_id "
    "LEFT JOIN match_results m ON m.application_id = a.application_id "
)


def _filter_sql(filters):
    """(sql, params) for the validated filters. `filters` may hold min_score, skill,
    min_experience and status; anything absent is not applied."""
    clauses, params = [], []
    if "min_score" in filters:
        clauses.append("(a.processing_status = 'done' AND m.match_score >= ?)")
        params.append(filters["min_score"])
    if "skill" in filters:
        # Skills are stored as JSON text. LIKE is case-insensitive for ASCII; % _ \ in the
        # recruiter's text are escaped so they match themselves.
        clauses.append("p.skills LIKE ? ESCAPE '\\'")
        params.append(f"%{escape_like(filters['skill'])}%")
    if "min_experience" in filters:
        clauses.append("p.experience_years >= ?")
        params.append(filters["min_experience"])
    if "status" in filters:
        clauses.append("a.status = ?")
        params.append(filters["status"])
    return (" AND ".join(clauses) or "1 = 1"), params


def list_for_job(job_id, filters, limit, offset):
    """One JOIN query for a page of rows: analysed applicants first (best score, then earlier
    application), then the unanalysed ones (earlier application first)."""
    where, params = _filter_sql(filters)
    return get_db().execute(
        "SELECT a.application_id, a.status, a.processing_status, a.applied_at, "
        "       u.full_name AS account_name, u.email AS account_email, p.full_name AS parsed_name, p.experience_years, "
        f"      m.match_score, {_ANALYSED} AS analysed "
        f"{_FROM}"
        f"WHERE a.job_id = ? AND {where} "
        f"ORDER BY {_ANALYSED} DESC, CASE WHEN {_ANALYSED} THEN m.match_score END DESC, "
        "         a.applied_at ASC, a.application_id ASC "
        "LIMIT ? OFFSET ?",
        (job_id, *params, limit, offset),
    ).fetchall()


def counts_for_job(job_id, filters):
    """One query for every number the page needs: all applicants (M), those matching the
    filters (N), and the figures for the pool summary (always for the whole job)."""
    where, params = _filter_sql(filters)
    return get_db().execute(
        "SELECT COUNT(*) AS total, "
        f"COALESCE(SUM(CASE WHEN {where} THEN 1 ELSE 0 END), 0) AS matching, "
        f"COALESCE(SUM(CASE WHEN {_ANALYSED} THEN 1 ELSE 0 END), 0) AS analysed, "
        f"AVG(CASE WHEN {_ANALYSED} THEN m.match_score END) AS average_score, "
        "COALESCE(SUM(CASE WHEN a.status = 'shortlisted' THEN 1 ELSE 0 END), 0) AS shortlisted "
        f"{_FROM}"
        "WHERE a.job_id = ?",
        (*params, job_id),
    ).fetchone()


def top_skills_for_job(job_id, limit):
    """Stored skills (JSON text) of the best-scoring analysed applicants, for the pool summary."""
    return get_db().execute(
        "SELECT p.skills "
        "FROM applications a "
        "JOIN match_results m ON m.application_id = a.application_id "
        "JOIN parsed_resumes p ON p.application_id = a.application_id "
        "WHERE a.job_id = ? AND a.processing_status = 'done' "
        "ORDER BY m.match_score DESC, a.applied_at ASC, a.application_id ASC LIMIT ?",
        (job_id, limit),
    ).fetchall()


def get_detail(application_id, recruiter_id):
    """One application with its job, the account, and the parsed/match columns under the
    same names that screening_service.result_view_from_row() reads. None when the
    application is missing or its job belongs to someone else."""
    return get_db().execute(
        "SELECT a.application_id, a.job_id, a.status, a.processing_status, a.applied_at, "
        "       a.resume_path, a.resume_original_name, "
        "       j.title AS job_title, j.status AS job_status, "
        "       u.full_name AS account_name, u.email AS account_email, "
        "       p.full_name, p.contact, p.skills, p.education, p.experience, p.experience_years, "
        "       p.projects, m.match_score, m.strengths, m.missing_skills, m.explanation, "
        "       COALESCE(m.ai_provider, p.ai_provider) AS ai_provider "
        "FROM applications a "
        "JOIN jobs j ON j.job_id = a.job_id "
        "JOIN users u ON u.user_id = a.applicant_id "
        "LEFT JOIN parsed_resumes p ON p.application_id = a.application_id "
        "LEFT JOIN match_results m ON m.application_id = a.application_id "
        "WHERE a.application_id = ? AND j.recruiter_id = ?",
        (application_id, recruiter_id),
    ).fetchone()


def update_status(application_id, recruiter_id, new_status):
    """Change ONLY applications.status. Ownership is part of the UPDATE itself (the job must
    belong to this recruiter), so another recruiter's row can never change. Returns the number
    of rows matched: 1 even when the status was already that value (a repeat is harmless),
    0 for a missing or foreign application."""
    db = get_db()
    try:
        cur = db.execute(
            "UPDATE applications SET status = ? "
            "WHERE application_id = ? "
            "  AND job_id IN (SELECT job_id FROM jobs WHERE recruiter_id = ?)",
            (new_status, application_id, recruiter_id),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return cur.rowcount


def identity(application_id, recruiter_id):
    """job_id and the display name (parsed name, else account name) for a flash message."""
    return get_db().execute(
        "SELECT a.job_id, COALESCE(NULLIF(TRIM(p.full_name), ''), u.full_name) AS name "
        "FROM applications a "
        "JOIN jobs j ON j.job_id = a.job_id "
        "JOIN users u ON u.user_id = a.applicant_id "
        "LEFT JOIN parsed_resumes p ON p.application_id = a.application_id "
        "WHERE a.application_id = ? AND j.recruiter_id = ?",
        (application_id, recruiter_id),
    ).fetchone()


# --- demo data (flask seed-demo-applications) ---------------------------------------------------

def first_open_job_id(recruiter_id):
    """The recruiter's oldest open job (lowest job_id), or None."""
    row = get_db().execute(
        "SELECT job_id FROM jobs WHERE recruiter_id = ? AND status = 'open' "
        "ORDER BY job_id ASC LIMIT 1",
        (recruiter_id,),
    ).fetchone()
    return row["job_id"] if row else None


def create_demo_application(job_id, applicant_id, resume_path, original_name, resume_text,
                            status, processing_status, applied_at, parsed=None, match=None):
    """Insert one application and, when given, its parsed resume and match result, in ONE
    transaction. `parsed` and `match` are dicts whose list fields are already JSON text."""
    db = get_db()
    try:
        cur = db.execute(
            "INSERT INTO applications (job_id, applicant_id, resume_path, resume_original_name, "
            "resume_text, status, processing_status, applied_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (job_id, applicant_id, resume_path, original_name, resume_text,
             status, processing_status, applied_at),
        )
        application_id = cur.lastrowid
        if parsed:
            db.execute(
                "INSERT INTO parsed_resumes (application_id, full_name, contact, skills, education, "
                "experience, experience_years, projects, ai_provider) "
                "VALUES (:application_id, :full_name, :contact, :skills, :education, :experience, "
                ":experience_years, :projects, :ai_provider)",
                {**parsed, "application_id": application_id},
            )
        if match:
            db.execute(
                "INSERT INTO match_results (application_id, match_score, strengths, missing_skills, "
                "explanation, ai_provider) VALUES (:application_id, :match_score, :strengths, "
                ":missing_skills, :explanation, :ai_provider)",
                {**match, "application_id": application_id},
            )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return application_id
