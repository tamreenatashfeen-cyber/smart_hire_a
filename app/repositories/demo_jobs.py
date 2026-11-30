"""Demo jobs for the dashboard demo data (step 8): `flask seed-demo-applications --dashboard`.
Only used by that command. All values are bound parameters."""
from app.db import get_db


def find_job_id(recruiter_id, title):
    """The recruiter's job with exactly this title (lowest job_id), or None."""
    row = get_db().execute(
        "SELECT job_id FROM jobs WHERE recruiter_id = ? AND title = ? ORDER BY job_id ASC LIMIT 1",
        (recruiter_id, title),
    ).fetchone()
    return row["job_id"] if row else None


def create_job(recruiter_id, title, description, required_skills, min_experience, status, created_at, closed_at):
    db = get_db()
    try:
        cur = db.execute(
            "INSERT INTO jobs (recruiter_id, title, description, required_skills, min_experience, "
            "status, created_at, closed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (recruiter_id, title, description, required_skills, min_experience, status, created_at, closed_at),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return cur.lastrowid
