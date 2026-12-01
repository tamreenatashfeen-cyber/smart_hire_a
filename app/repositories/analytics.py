"""Dashboard numbers (step 8): SQL aggregates for ONE recruiter's own jobs.

Every query is scoped through jobs.recruiter_id and uses bound parameters only. There are seven
bounded queries in total whatever the amount of data; nothing here runs per row. "Analysed" uses the
same definition as the ranked list (review._ANALYSED), so the dashboard and that page agree."""
from app.db import get_db
from app.repositories.review import _ANALYSED


def totals(recruiter_id):
    """One row: total_jobs, open_jobs, applications, shortlisted, analysed, average_score.
    An aggregate without GROUP BY always returns exactly one row, also when there are no
    applications (counts are 0, average_score is NULL)."""
    return get_db().execute(
        "SELECT "
        "  (SELECT COUNT(*) FROM jobs WHERE recruiter_id = :r) AS total_jobs, "
        "  (SELECT COUNT(*) FROM jobs WHERE recruiter_id = :r AND status = 'open') AS open_jobs, "
        "  COUNT(a.application_id) AS applications, "
        "  COALESCE(SUM(CASE WHEN a.status = 'shortlisted' THEN 1 ELSE 0 END), 0) AS shortlisted, "
        f"  COALESCE(SUM(CASE WHEN {_ANALYSED} THEN 1 ELSE 0 END), 0) AS analysed, "
        f"  AVG(CASE WHEN {_ANALYSED} THEN m.match_score END) AS average_score "
        "FROM jobs j "
        "JOIN applications a ON a.job_id = j.job_id "
        "LEFT JOIN match_results m ON m.application_id = a.application_id "
        "WHERE j.recruiter_id = :r",
        {"r": recruiter_id},
    ).fetchone()


def applications_per_job(recruiter_id, limit):
    """The recruiter's jobs (open and closed) with their application counts, busiest first.
    Jobs without applications are included with 0."""
    return get_db().execute(
        "SELECT j.job_id, j.title, j.status, COUNT(a.application_id) AS applications "
        "FROM jobs j LEFT JOIN applications a ON a.job_id = j.job_id "
        "WHERE j.recruiter_id = ? "
        "GROUP BY j.job_id, j.title, j.status "
        "ORDER BY applications DESC, j.job_id DESC LIMIT ?",
        (recruiter_id, limit),
    ).fetchall()


def skill_rows(recruiter_id):
    """(applicant_id, skills JSON text) for every analysed application on the recruiter's jobs.
    One query; the service parses the JSON defensively because stored text can be corrupt."""
    return get_db().execute(
        "SELECT a.applicant_id, p.skills "
        "FROM applications a "
        "JOIN jobs j ON j.job_id = a.job_id "
        "JOIN parsed_resumes p ON p.application_id = a.application_id "
        "JOIN match_results m ON m.application_id = a.application_id "
        f"WHERE j.recruiter_id = ? AND {_ANALYSED} AND p.skills IS NOT NULL",
        (recruiter_id,),
    ).fetchall()


def score_buckets(recruiter_id):
    """(bucket, n) pairs for analysed applications: bucket 0 = scores 0-9 ... bucket 9 = 90-100
    (a score of 100 is folded into bucket 9). CAST makes the division whole-number even if a
    score was stored as a real number."""
    return get_db().execute(
        "SELECT MIN(CAST(m.match_score / 10 AS INTEGER), 9) AS bucket, COUNT(*) AS n "
        "FROM applications a "
        "JOIN jobs j ON j.job_id = a.job_id "
        "JOIN match_results m ON m.application_id = a.application_id "
        f"WHERE j.recruiter_id = ? AND {_ANALYSED} "
        "GROUP BY bucket",
        (recruiter_id,),
    ).fetchall()


def score_distribution(recruiter_id):
    """Five count buckets for the recruiter dashboard's score distribution chart."""
    return get_db().execute(
        "SELECT CASE "
        "         WHEN m.match_score BETWEEN 0 AND 20 THEN 0 "
        "         WHEN m.match_score BETWEEN 21 AND 40 THEN 1 "
        "         WHEN m.match_score BETWEEN 41 AND 60 THEN 2 "
        "         WHEN m.match_score BETWEEN 61 AND 80 THEN 3 "
        "         WHEN m.match_score BETWEEN 81 AND 100 THEN 4 "
        "       END AS bucket, COUNT(*) AS n "
        "FROM applications a "
        "JOIN jobs j ON j.job_id = a.job_id "
        "JOIN match_results m ON m.application_id = a.application_id "
        f"WHERE j.recruiter_id = ? AND {_ANALYSED} "
        "GROUP BY bucket",
        (recruiter_id,),
    ).fetchall()


def application_status_counts(recruiter_id):
    """Application counts by stored status for this recruiter's jobs."""
    return get_db().execute(
        "SELECT a.status, COUNT(*) AS n "
        "FROM applications a JOIN jobs j ON j.job_id = a.job_id "
        "WHERE j.recruiter_id = ? "
        "GROUP BY a.status",
        (recruiter_id,),
    ).fetchall()


def recent_applications(recruiter_id, limit=5):
    """The newest applications for this recruiter's jobs, with safe display fields."""
    return get_db().execute(
        "SELECT a.application_id, a.status, u.full_name AS applicant_name, "
        "       j.title AS job_title, "
        "       CASE WHEN a.processing_status = 'done' THEN m.match_score END AS match_score "
        "FROM applications a "
        "JOIN jobs j ON j.job_id = a.job_id "
        "JOIN users u ON u.user_id = a.applicant_id "
        "LEFT JOIN match_results m ON m.application_id = a.application_id "
        "WHERE j.recruiter_id = ? "
        "ORDER BY a.applied_at DESC, a.application_id DESC LIMIT ?",
        (recruiter_id, limit),
    ).fetchall()
