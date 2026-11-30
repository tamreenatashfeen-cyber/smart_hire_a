-- SmartHire database schema (SQLite). Implements Figure 2.4 of the design
-- document. Foreign keys are enforced by running PRAGMA foreign_keys = ON on
-- every connection (see app/db.py).
--
-- Two additions to the ERD: applications.processing_status tracks whether the
-- AI analysis is queued, running, finished or failed (needed for NFR-01 and
-- NFR-08, so a failed analysis can be shown and reprocessed), and
-- applications.resume_original_name keeps the uploaded file name for display
-- and download. Databases created before step 3 get that column from
-- _migrate() in app/db.py, because CREATE TABLE IF NOT EXISTS never alters
-- an existing table.

CREATE TABLE IF NOT EXISTS users (
    user_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name     TEXT NOT NULL,
    email         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('Recruiter', 'Applicant')),
    created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS jobs (
    job_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    recruiter_id    INTEGER NOT NULL REFERENCES users (user_id),
    title           TEXT NOT NULL,
    description     TEXT NOT NULL,
    required_skills TEXT NOT NULL DEFAULT '',          -- comma-separated
    min_experience  REAL NOT NULL DEFAULT 0 CHECK (min_experience >= 0),  -- years
    status          TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    closed_at       DATETIME
);

CREATE TABLE IF NOT EXISTS applications (
    application_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id            INTEGER NOT NULL REFERENCES jobs (job_id) ON DELETE CASCADE,
    applicant_id      INTEGER NOT NULL REFERENCES users (user_id),
    resume_path       TEXT NOT NULL,                   -- generated file name inside UPLOAD_FOLDER
    resume_original_name TEXT,                         -- name the applicant uploaded, display only (step 3)
    resume_text       TEXT,
    status            TEXT NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'shortlisted', 'rejected', 'on_hold')),
    processing_status TEXT NOT NULL DEFAULT 'queued'
                      CHECK (processing_status IN ('queued', 'processing', 'done', 'failed')),
    applied_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (job_id, applicant_id)                      -- apply once per job (NFR-10)
);

CREATE TABLE IF NOT EXISTS parsed_resumes (
    parsed_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id   INTEGER NOT NULL UNIQUE
                     REFERENCES applications (application_id) ON DELETE CASCADE,
    full_name        TEXT,
    contact          TEXT,
    skills           TEXT,                              -- JSON text
    education        TEXT,                              -- JSON text
    experience       TEXT,                              -- JSON text
    experience_years REAL,
    projects         TEXT,                              -- JSON text
    ai_provider      TEXT
);

CREATE TABLE IF NOT EXISTS match_results (
    result_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL UNIQUE
                   REFERENCES applications (application_id) ON DELETE CASCADE,
    match_score    INTEGER NOT NULL CHECK (match_score BETWEEN 0 AND 100),
    strengths      TEXT,
    missing_skills TEXT,
    explanation    TEXT,
    ai_provider    TEXT,
    scored_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS interview_questions (
    question_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL
                   REFERENCES applications (application_id) ON DELETE CASCADE,
    question_type  TEXT NOT NULL CHECK (question_type IN ('technical', 'behavioral')),
    question_text  TEXT NOT NULL,
    created_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS resume_feedback (
    feedback_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL UNIQUE
                   REFERENCES applications (application_id) ON DELETE CASCADE,
    feedback_text  TEXT NOT NULL,
    created_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS email_logs (
    email_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL REFERENCES users (user_id),
    application_id INTEGER REFERENCES applications (application_id) ON DELETE CASCADE,
                   -- NULL for daily summaries, which belong to no single application
    email_type     TEXT NOT NULL
                   CHECK (email_type IN ('received', 'shortlisted', 'rejected', 'daily_summary')),
    subject        TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('sent', 'failed')),
    error_message  TEXT,        -- short safe reason when status is 'failed' (step 7); never a password or message text
    sent_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_jobs_recruiter        ON jobs (recruiter_id);
CREATE INDEX IF NOT EXISTS idx_applications_job_id   ON applications (job_id);
CREATE INDEX IF NOT EXISTS idx_applications_status   ON applications (status);
CREATE INDEX IF NOT EXISTS idx_applications_applicant ON applications (applicant_id);
CREATE INDEX IF NOT EXISTS idx_match_results_score   ON match_results (match_score);
CREATE INDEX IF NOT EXISTS idx_email_logs_user       ON email_logs (user_id);
