"""SQL for step 6: the context the AI needs, interview questions, and resume feedback.
Parameterised statements only; the SQL text joined below is fixed fragments from this file.

Two guards live here because only the database can make them airtight:
- save_questions() checks "no questions yet" and inserts all 8 rows inside ONE transaction that
  starts with BEGIN IMMEDIATE (it takes the write lock first), so two simultaneous requests can
  never both insert: the second one waits, then sees the rows and stores nothing;
- save_feedback() is INSERT OR IGNORE on the UNIQUE application_id, so a second writer is
  ignored instead of raising."""
from app.db import get_db

_CONTEXT = (
    "SELECT a.application_id, a.status, a.processing_status, a.resume_text, "
    "       j.title AS job_title, j.description AS job_description, "
    "       j.required_skills AS job_required_skills, j.min_experience AS job_min_experience, "
    "       p.skills AS parsed_skills, m.match_score, m.strengths, m.missing_skills "
    "FROM applications a "
    "JOIN jobs j ON j.job_id = a.job_id "
    "LEFT JOIN parsed_resumes p ON p.application_id = a.application_id "
    "LEFT JOIN match_results m ON m.application_id = a.application_id "
)


def context_for_recruiter(application_id, recruiter_id):
    """The application with job and analysis, only when the job is this recruiter's."""
    return get_db().execute(
        _CONTEXT + "WHERE a.application_id = ? AND j.recruiter_id = ?", (application_id, recruiter_id)
    ).fetchone()


def context_for_applicant(application_id, applicant_id):
    """The same, only when the application is this applicant's."""
    return get_db().execute(
        _CONTEXT + "WHERE a.application_id = ? AND a.applicant_id = ?", (application_id, applicant_id)
    ).fetchone()


def context_for_worker(application_id):
    """The same, with no owner check: only the background worker (which has the id from the
    analysis it just finished) calls this."""
    return get_db().execute(_CONTEXT + "WHERE a.application_id = ?", (application_id,)).fetchone()


# --- interview questions ---------------------------------------------------------------------

def list_questions(application_id):
    return get_db().execute(
        "SELECT question_id, question_type, question_text, created_at FROM interview_questions "
        "WHERE application_id = ? ORDER BY question_id ASC",
        (application_id,),
    ).fetchall()


def count_questions(application_id):
    return get_db().execute(
        "SELECT COUNT(*) AS n FROM interview_questions WHERE application_id = ?", (application_id,)
    ).fetchone()["n"]


def save_questions(application_id, recruiter_id, technical, behavioral):
    """Insert the questions, once. Returns:
      'saved'        all rows were inserted (one transaction)
      'exists'       questions were already there; nothing was written
      'not_allowed'  the application is no longer shortlisted and analysed (the recruiter changed
                     it while the AI was working); nothing was written
      'missing'      the application is gone or not this recruiter's; nothing was written
    The checks and the insert share one BEGIN IMMEDIATE transaction."""
    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT a.status, a.processing_status FROM applications a "
            "JOIN jobs j ON j.job_id = a.job_id "
            "WHERE a.application_id = ? AND j.recruiter_id = ?",
            (application_id, recruiter_id),
        ).fetchone()
        if row is None:
            db.rollback()
            return "missing"
        existing = db.execute(
            "SELECT COUNT(*) AS n FROM interview_questions WHERE application_id = ?", (application_id,)
        ).fetchone()["n"]
        if existing:
            db.rollback()
            return "exists"
        if row["status"] != "shortlisted" or row["processing_status"] != "done":
            db.rollback()
            return "not_allowed"
        rows = [(application_id, "technical", text) for text in technical]
        rows += [(application_id, "behavioral", text) for text in behavioral]
        db.executemany(
            "INSERT INTO interview_questions (application_id, question_type, question_text) VALUES (?, ?, ?)",
            rows,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return "saved"


# --- resume feedback ---------------------------------------------------------------------------

def get_feedback(application_id):
    return get_db().execute(
        "SELECT feedback_text, created_at FROM resume_feedback WHERE application_id = ?",
        (application_id,),
    ).fetchone()


def save_feedback(application_id, feedback_text):
    """INSERT OR IGNORE, and only for an analysed ('done') application. Returns True when this
    call stored the row, False when a row already existed (or the application is not 'done').
    Never touches the application row."""
    db = get_db()
    try:
        cur = db.execute(
            "INSERT OR IGNORE INTO resume_feedback (application_id, feedback_text) "
            "SELECT ?, ? WHERE EXISTS "
            "  (SELECT 1 FROM applications WHERE application_id = ? AND processing_status = 'done')",
            (application_id, feedback_text, application_id),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return cur.rowcount == 1
