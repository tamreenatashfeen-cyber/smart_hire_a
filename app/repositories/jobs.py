"""Job queries. Recruiter-side functions always take recruiter_id so one
recruiter can never read or change another one's jobs (NFR-03)."""
from app.db import get_db

# Newest first. created_at only has 1 second resolution, so job_id breaks ties.
_NEWEST_FIRST = "ORDER BY j.created_at DESC, j.job_id DESC"


# --- recruiter side ---------------------------------------------------------

def create(recruiter_id, title, description, required_skills, min_experience):
    db = get_db()
    cur = db.execute(
        "INSERT INTO jobs (recruiter_id, title, description, required_skills, min_experience) "
        "VALUES (?, ?, ?, ?, ?)",
        (recruiter_id, title, description, required_skills, min_experience),
    )
    db.commit()
    return cur.lastrowid


def get_for_recruiter(job_id, recruiter_id):
    return get_db().execute(
        "SELECT * FROM jobs WHERE job_id = ? AND recruiter_id = ?",
        (job_id, recruiter_id),
    ).fetchone()


def list_for_recruiter(recruiter_id):
    return get_db().execute(
        "SELECT j.*, COUNT(a.application_id) AS application_count "
        "FROM jobs j LEFT JOIN applications a ON a.job_id = j.job_id "
        "WHERE j.recruiter_id = ? "
        "GROUP BY j.job_id " + _NEWEST_FIRST,
        (recruiter_id,),
    ).fetchall()


def count_for_recruiter(recruiter_id):
    row = get_db().execute(
        "SELECT COUNT(*) AS n FROM jobs WHERE recruiter_id = ?", (recruiter_id,)
    ).fetchone()
    return row["n"]


def title_exists(recruiter_id, title):
    return get_db().execute(
        "SELECT 1 FROM jobs WHERE recruiter_id = ? AND title = ?",
        (recruiter_id, title),
    ).fetchone() is not None


def update(job_id, recruiter_id, title, description, required_skills, min_experience):
    """Update an open job. Returns the number of rows changed (0 if the job
    is missing, not theirs, or already closed)."""
    db = get_db()
    cur = db.execute(
        "UPDATE jobs SET title = ?, description = ?, required_skills = ?, min_experience = ? "
        "WHERE job_id = ? AND recruiter_id = ? AND status = 'open'",
        (title, description, required_skills, min_experience, job_id, recruiter_id),
    )
    db.commit()
    return cur.rowcount


def close(job_id, recruiter_id):
    """Close an open job. Returns 0 when nothing changed, which keeps the
    original closed_at if the job was already closed."""
    db = get_db()
    cur = db.execute(
        "UPDATE jobs SET status = 'closed', closed_at = CURRENT_TIMESTAMP "
        "WHERE job_id = ? AND recruiter_id = ? AND status = 'open'",
        (job_id, recruiter_id),
    )
    db.commit()
    return cur.rowcount


def delete(job_id, recruiter_id):
    """Delete the job. Foreign keys cascade to applications and their
    child rows."""
    db = get_db()
    cur = db.execute(
        "DELETE FROM jobs WHERE job_id = ? AND recruiter_id = ?",
        (job_id, recruiter_id),
    )
    db.commit()
    return cur.rowcount


# --- applicant side ---------------------------------------------------------

def escape_like(text):
    """Make user text safe inside LIKE ... ESCAPE '\\' so that %, _ and \\
    match themselves instead of acting as wildcards."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_open(terms):
    """Open jobs where every term appears in the title, skills or description."""
    # Only fixed SQL fragments are joined here (one per term); the search
    # text itself always travels as a bound parameter.
    clause = (
        "(j.title LIKE ? ESCAPE '\\' "
        "OR j.required_skills LIKE ? ESCAPE '\\' "
        "OR j.description LIKE ? ESCAPE '\\')"
    )
    where = " AND ".join([clause] * len(terms)) if terms else "1 = 1"
    params = []
    for term in terms:
        pattern = f"%{escape_like(term)}%"
        params.extend([pattern, pattern, pattern])
    return get_db().execute(
        "SELECT j.*, u.full_name AS recruiter_name "
        "FROM jobs j JOIN users u ON u.user_id = j.recruiter_id "
        "WHERE j.status = 'open' AND " + where + " " + _NEWEST_FIRST,
        params,
    ).fetchall()


def get_open(job_id):
    return get_db().execute(
        "SELECT j.*, u.full_name AS recruiter_name "
        "FROM jobs j JOIN users u ON u.user_id = j.recruiter_id "
        "WHERE j.job_id = ? AND j.status = 'open'",
        (job_id,),
    ).fetchone()
