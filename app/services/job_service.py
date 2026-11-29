"""Job rules: validation, ownership, closing, deleting and searching
(FR-02, FR-03, NFR-03, NFR-06). No Flask request object in here."""
import logging
import math
import re
from pathlib import Path

from app.repositories import applications, jobs
from app.utils.skills import MAX_SKILL_LENGTH, MAX_SKILLS, join_skills, parse_skills

log = logging.getLogger(__name__)

TITLE_MIN, TITLE_MAX = 3, 120
DESCRIPTION_MIN, DESCRIPTION_MAX = 20, 5000
EXPERIENCE_MIN, EXPERIENCE_MAX = 0, 50
SEARCH_MAX_CHARS = 100
SEARCH_MAX_WORDS = 5

# Plain decimal numbers only. float() would also accept "nan", "inf", "1e3"
# and "1_0", none of which belong in a years field.
_NUMBER_RE = re.compile(r"^(?:[0-9]+\.?[0-9]*|\.[0-9]+)$")


# --- validation -------------------------------------------------------------

def parse_experience(raw):
    """Return (years, error). An empty field means 0 (the form default)."""
    text = (raw or "").strip()
    if not text:
        return 0.0, None
    message = f"Enter a number of years from {EXPERIENCE_MIN} to {EXPERIENCE_MAX}."
    if not _NUMBER_RE.match(text):
        return None, message
    value = float(text)
    # A very long digit string parses to inf, so check finiteness as well.
    if not math.isfinite(value) or not EXPERIENCE_MIN <= value <= EXPERIENCE_MAX:
        return None, message
    return value, None


def validate_job_form(form):
    """Check raw form values. Returns (clean, errors); clean is only usable
    when errors is empty."""
    errors = {}

    title = " ".join((form.get("title") or "").split())
    if not TITLE_MIN <= len(title) <= TITLE_MAX:
        errors["title"] = f"Enter a job title ({TITLE_MIN} to {TITLE_MAX} characters)."

    # Keep line breaks (the page shows them with CSS), normalise Windows ones.
    description = (form.get("description") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not DESCRIPTION_MIN <= len(description) <= DESCRIPTION_MAX:
        errors["description"] = (
            f"Enter a description ({DESCRIPTION_MIN} to {DESCRIPTION_MAX} characters)."
        )

    skills = parse_skills(form.get("required_skills"))
    if not skills:
        errors["required_skills"] = "Enter at least one required skill."
    elif len(skills) > MAX_SKILLS:
        errors["required_skills"] = f"Enter at most {MAX_SKILLS} skills."
    elif any(len(skill) > MAX_SKILL_LENGTH for skill in skills):
        errors["required_skills"] = f"Keep each skill to {MAX_SKILL_LENGTH} characters or fewer."

    experience, experience_error = parse_experience(form.get("min_experience"))
    if experience_error:
        errors["min_experience"] = experience_error

    clean = {
        "title": title,
        "description": description,
        "required_skills": join_skills(skills),
        "min_experience": experience,
    }
    return clean, errors


# --- recruiter actions ------------------------------------------------------

def list_recruiter_jobs(recruiter_id):
    return jobs.list_for_recruiter(recruiter_id)


def count_recruiter_jobs(recruiter_id):
    return jobs.count_for_recruiter(recruiter_id)


def get_owned_job(job_id, recruiter_id):
    """The job, or None if it does not exist or belongs to someone else.
    Callers answer 404 for both so job ids cannot be probed."""
    return jobs.get_for_recruiter(job_id, recruiter_id)


def create_job(recruiter_id, clean):
    return jobs.create(
        recruiter_id, clean["title"], clean["description"],
        clean["required_skills"], clean["min_experience"],
    )


def update_job(job_id, recruiter_id, clean):
    """True if saved. False if the job is closed or not theirs."""
    return jobs.update(
        job_id, recruiter_id, clean["title"], clean["description"],
        clean["required_skills"], clean["min_experience"],
    ) == 1


def close_job(job_id, recruiter_id):
    """True if this call closed it, False if it was already closed."""
    return jobs.close(job_id, recruiter_id) == 1


def application_count(job_id):
    return applications.count_for_job(job_id)


def delete_job(job_id, recruiter_id, upload_folder):
    """Delete a job, its applications (by cascade) and the resume files.

    Order matters: files are removed only after the database delete
    succeeded, and a file problem never undoes or blocks the delete.
    """
    if jobs.get_for_recruiter(job_id, recruiter_id) is None:
        return False
    resume_paths = applications.resume_paths_for_job(job_id)
    if jobs.delete(job_id, recruiter_id) != 1:
        return False
    remove_resume_files(resume_paths, upload_folder)
    return True


def remove_resume_files(resume_paths, upload_folder):
    """Delete resume files, but only ones that really sit inside the upload
    folder. Paths may be relative to it or absolute; a stored value such as
    '../secret.txt', an absolute path elsewhere, or a symlink pointing out
    resolves to somewhere outside and is skipped."""
    root = Path(upload_folder).resolve()
    for stored in resume_paths:
        try:
            path = Path(stored)
            if not path.is_absolute():
                path = root / path
            resolved = path.resolve()
            if resolved == root or not resolved.is_relative_to(root):
                log.warning("Skipped resume outside the upload folder: %r", stored)
                continue
            if resolved.is_file():
                resolved.unlink()
        except (OSError, ValueError) as exc:  # e.g. permissions, NUL in a path
            log.warning("Could not delete resume file %r: %s", stored, exc)


# --- applicant browsing -----------------------------------------------------

def search_terms(q):
    """Clean the search box text. Returns (words, display_text)."""
    text = (q or "").strip()[:SEARCH_MAX_CHARS]
    words = text.split()[:SEARCH_MAX_WORDS]
    return words, " ".join(words)


def search_open_jobs(q):
    """Open jobs matching every word. Returns (rows, cleaned_query)."""
    words, display = search_terms(q)
    return jobs.search_open(words), display


def get_open_job(job_id):
    return jobs.get_open(job_id)
