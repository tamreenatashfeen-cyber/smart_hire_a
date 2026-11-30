"""SQL for step 7 (email notifications). The only module that touches email_logs; it also holds
the read queries the applicant emails and the daily summary need. Every query is parameterised.
Times in the database are UTC text like 'YYYY-MM-DD HH:MM:SS', so a text comparison is correct."""
from app.db import get_db


def add(user_id, application_id, email_type, subject, status, error_message=None):
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO email_logs (user_id, application_id, email_type, subject, status, error_message) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, application_id, email_type, subject, status, error_message),
    )
    conn.commit()
    return cur.lastrowid


def has_sent(application_id, email_type):
    """True when an email of this type was already SENT for this application (a failed attempt
    does not count, so it can be retried)."""
    row = get_db().execute(
        "SELECT 1 FROM email_logs WHERE application_id = ? AND email_type = ? AND status = 'sent' LIMIT 1",
        (application_id, email_type),
    ).fetchone()
    return row is not None


def get_application_context(application_id):
    """Who to email and what about, for one application (or None)."""
    return get_db().execute(
        "SELECT a.application_id, a.status, u.user_id AS applicant_id, u.full_name AS applicant_name, "
        "       u.email AS applicant_email, j.title AS job_title "
        "FROM applications a "
        "JOIN users u ON u.user_id = a.applicant_id "
        "JOIN jobs j ON j.job_id = a.job_id "
        "WHERE a.application_id = ?",
        (application_id,),
    ).fetchone()


def recruiters_with_new_applications(cutoff):
    """Recruiters with at least one application on their own jobs applied at or after `cutoff`."""
    return get_db().execute(
        "SELECT DISTINCT u.user_id, u.full_name, u.email "
        "FROM users u "
        "JOIN jobs j ON j.recruiter_id = u.user_id "
        "JOIN applications a ON a.job_id = j.job_id "
        "WHERE u.role = 'Recruiter' AND a.applied_at >= ? "
        "ORDER BY u.user_id",
        (cutoff,),
    ).fetchall()


def new_counts_per_job(recruiter_id, cutoff):
    return get_db().execute(
        "SELECT j.job_id, j.title, COUNT(*) AS new_count "
        "FROM jobs j JOIN applications a ON a.job_id = j.job_id "
        "WHERE j.recruiter_id = ? AND a.applied_at >= ? "
        "GROUP BY j.job_id, j.title "
        "ORDER BY new_count DESC, j.title, j.job_id",
        (recruiter_id, cutoff),
    ).fetchall()


def top_scores(recruiter_id, cutoff, limit):
    """Best scores among ANALYSED new applications on this recruiter's jobs. Name and score only."""
    return get_db().execute(
        "SELECT u.full_name AS applicant_name, m.match_score AS match_score "
        "FROM applications a "
        "JOIN jobs j ON j.job_id = a.job_id "
        "JOIN users u ON u.user_id = a.applicant_id "
        "JOIN match_results m ON m.application_id = a.application_id "
        "WHERE j.recruiter_id = ? AND a.applied_at >= ? AND a.processing_status = 'done' "
        "ORDER BY m.match_score DESC, a.applied_at ASC, a.application_id ASC "
        "LIMIT ?",
        (recruiter_id, cutoff, limit),
    ).fetchall()
