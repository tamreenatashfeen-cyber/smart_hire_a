"""Screening one application: build the prompts, ask the AI once (parse + score),
validate and clean the answer, and save it. No Flask imports.

Defences against a hostile resume (prompt injection), all in code:
- the resume and the job text only ever go into the USER prompt, between delimiter lines;
  the SYSTEM prompt never contains any of that text;
- every delimiter-looking string is removed from that text first, so it cannot close its own
  block and start "instructions" outside it;
- the resume is cut to AI_MAX_RESUME_CHARS;
- the model's answer is untrusted too: validate_analysis() checks types, clamps the score,
  strips control characters and limits sizes before anything reaches the database or a page.
A mock cannot prove that a real model resists injection: see the manual test in the README.
"""
import json
import logging
import math
import re
from pathlib import Path
from string import Template

from app.repositories import applications as applications_repo
from app.services import ai_client
from app.services.ai_client import AIBadOutputError
from app.utils.skills import split_skills

log = logging.getLogger(__name__)

PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"
SYSTEM_PROMPT_FILE = "analyze_resume_system.txt"
USER_PROMPT_FILE = "analyze_resume_user.txt"

# Size limits for what the AI may put in the database (the validator enforces them).
LEN_NAME = 100
LEN_CONTACT = 120
LEN_SKILL = 60
LEN_STRENGTH = 300
LEN_MISSING = 80
LEN_EXPLANATION = 1200
LEN_SHORT = 120       # degree, institution, title, company, project name
LEN_PERIOD = 60
LEN_SUMMARY = 500
MAX_STRENGTHS = 8
MAX_MISSING = 8
MAX_SKILLS = 50
MAX_EDUCATION = 5
MAX_EXPERIENCE = 8
MAX_PROJECTS = 8
MAX_EXPERIENCE_YEARS = 60

_CUT_MARKER = "\n[... the rest of the resume was cut here ...]"


class PromptError(Exception):
    """A prompt file is missing or has a broken placeholder."""


# --- prompts --------------------------------------------------------------------------------

def load_prompt(name):
    try:
        return (PROMPT_DIR / name).read_text(encoding="utf-8")
    except OSError:
        raise PromptError(f"Prompt file not found or unreadable: {name}") from None


_DELIMITER = re.compile(r"<<<\s*(?:JOB|RESUME)_(?:START|END)\s*>>>", re.IGNORECASE)


def neutralise_delimiters(text):
    """Remove every JOB/RESUME start/end marker, in any case or spacing. Repeats until none is
    left, because removing one can join the pieces around it into a new one
    ('<<<RESUME_<<<RESUME_END>>>END>>>')."""
    text = text or ""
    while True:
        cleaned = _DELIMITER.sub("", text)
        if cleaned == text:
            return cleaned
        text = cleaned


def _number_text(value):
    try:
        return f"{float(value or 0):g}"
    except (TypeError, ValueError):
        return "0"


def build_prompts(job, resume_text, max_chars):
    """(system_prompt, user_prompt, truncated, required_skills).

    `job` has job_title, job_description, job_required_skills, job_min_experience. Placeholders
    are filled with string.Template, never str.format (the JSON example has braces), and a value
    is inserted as it is (a '$' inside a resume is not a placeholder)."""
    required = split_skills(neutralise_delimiters(job.get("job_required_skills") or ""))
    resume = neutralise_delimiters(resume_text or "")
    truncated = len(resume) > max_chars
    if truncated:
        resume = resume[:max_chars].rstrip() + _CUT_MARKER

    values = {
        "job_start": ai_client.JOB_START, "job_end": ai_client.JOB_END,
        "resume_start": ai_client.RESUME_START, "resume_end": ai_client.RESUME_END,
        "job_title": neutralise_delimiters(job.get("job_title") or ""),
        "job_description": neutralise_delimiters(job.get("job_description") or ""),
        "min_experience": _number_text(job.get("job_min_experience")),
        "required_skills": ", ".join(required) or "(none listed)",
        "resume_text": resume,
    }
    try:
        system = Template(load_prompt(SYSTEM_PROMPT_FILE)).substitute(values)
        user = Template(load_prompt(USER_PROMPT_FILE)).substitute(values)
    except (KeyError, ValueError):
        raise PromptError("A prompt file has a placeholder this program does not know") from None
    return system, user, truncated, required


# --- the validator -----------------------------------------------------------------------------

_UNSAFE_CHARS = re.compile(
    "[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]"
)
_PLAIN_NUMBER = re.compile(r"^[+-]?\d+(?:\.\d+)?$")


def _clean_text(text, limit):
    """Control and invisible characters become spaces, whitespace is collapsed, length is limited."""
    text = " ".join(_UNSAFE_CHARS.sub(" ", text).split())
    if len(text) > limit:
        text = text[:limit - 1].rstrip() + "\u2026"
    return text


def _to_number(value, allow_percent):
    """A finite float from a number or a plain numeric string ('85', '85%', '4.5'); else None.
    Booleans, NaN, infinity, 'high', '1e5' and '80/100' give None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if allow_percent and text.endswith("%"):
            text = text[:-1].strip()
        if not _PLAIN_NUMBER.match(text):
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _clean_score(value):
    number = _to_number(value, allow_percent=True)
    if number is None:
        raise AIBadOutputError("match_score is not a usable number")
    number = max(0.0, min(100.0, number))
    return int(math.floor(number + 0.5))  # 84.5 -> 85, never banker's rounding


def _clean_years(value):
    number = _to_number(value, allow_percent=False)
    if number is None:
        return None
    return round(max(0.0, min(float(MAX_EXPERIENCE_YEARS), number)), 1)


def _text_field(data, key, limit, required=False):
    value = data.get(key)
    if value is None:
        if required:
            raise AIBadOutputError(f"{key} is missing")
        return ""
    if not isinstance(value, str):
        raise AIBadOutputError(f"{key} must be text")
    return _clean_text(value, limit)


def _string_list(data, key, limit_each, max_items, required=False):
    value = data.get(key)
    if value is None:
        if required:
            raise AIBadOutputError(f"{key} is missing")
        return []
    if not isinstance(value, list):
        raise AIBadOutputError(f"{key} must be a list")
    cleaned, seen = [], set()
    for item in value:
        if not isinstance(item, str):
            raise AIBadOutputError(f"{key} must contain only text")
        text = _clean_text(item, limit_each)
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            cleaned.append(text)
    return cleaned[:max_items]


def _sub_text(item, key, limit):
    value = item.get(key)
    if value is None:
        return ""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise AIBadOutputError(f"{key} must be text")
    return _clean_text(str(value), limit)


def _object_list(data, key, fields, max_items):
    """`fields` is ((name, limit), ...). Missing sub-fields become empty strings."""
    value = data.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise AIBadOutputError(f"{key} must be a list")
    cleaned = []
    for item in value:
        if not isinstance(item, dict):
            raise AIBadOutputError(f"{key} must contain only objects")
        entry = {name: _sub_text(item, name, limit) for name, limit in fields}
        if any(entry.values()):
            cleaned.append(entry)
    return cleaned[:max_items]


_EDUCATION_FIELDS = (("degree", LEN_SHORT), ("institution", LEN_SHORT), ("years", LEN_PERIOD))
_EXPERIENCE_FIELDS = (("title", LEN_SHORT), ("company", LEN_SHORT), ("period", LEN_PERIOD),
                      ("summary", LEN_SUMMARY))
_PROJECT_FIELDS = (("name", LEN_SHORT), ("summary", LEN_SUMMARY))


def validate_analysis(data):
    """Check and clean the model's JSON. Raises AIBadOutputError (a failed attempt) when it is
    unusable; otherwise returns a NEW dict with exactly the expected keys. The input is not
    changed, and unknown keys (for example 'status') are dropped."""
    if not isinstance(data, dict):
        raise AIBadOutputError("the reply is not a JSON object")

    explanation = _text_field(data, "explanation", LEN_EXPLANATION, required=True)
    if not explanation:
        raise AIBadOutputError("explanation is empty")
    if data.get("match_score") is None:
        raise AIBadOutputError("match_score is missing")

    return {
        "full_name": _text_field(data, "full_name", LEN_NAME),
        "contact": _text_field(data, "contact", LEN_CONTACT),
        "skills": _string_list(data, "skills", LEN_SKILL, MAX_SKILLS),
        "education": _object_list(data, "education", _EDUCATION_FIELDS, MAX_EDUCATION),
        "experience": _object_list(data, "experience", _EXPERIENCE_FIELDS, MAX_EXPERIENCE),
        "experience_years": _clean_years(data.get("experience_years")),
        "projects": _object_list(data, "projects", _PROJECT_FIELDS, MAX_PROJECTS),
        "match_score": _clean_score(data["match_score"]),
        "strengths": _string_list(data, "strengths", LEN_STRENGTH, MAX_STRENGTHS, required=True),
        "missing_skills": _string_list(data, "missing_skills", LEN_MISSING, MAX_MISSING, required=True),
        "explanation": explanation,
    }


# --- processing one application -----------------------------------------------------------------

class _NotReadyError(Exception):
    """The application cannot be analysed (no resume text, job gone). Safe to show in a log."""


def _dumps(value):
    return json.dumps(value, ensure_ascii=False)


def _rows_to_save(cleaned):
    parsed = {
        "full_name": cleaned["full_name"], "contact": cleaned["contact"],
        "skills": _dumps(cleaned["skills"]), "education": _dumps(cleaned["education"]),
        "experience": _dumps(cleaned["experience"]), "experience_years": cleaned["experience_years"],
        "projects": _dumps(cleaned["projects"]),
    }
    match = {
        "match_score": cleaned["match_score"], "strengths": _dumps(cleaned["strengths"]),
        "missing_skills": _dumps(cleaned["missing_skills"]), "explanation": cleaned["explanation"],
    }
    return parsed, match


def process_application(settings, application_id, already_claimed=False):
    """Analyse one application and save the result.

    Needs an app context (the repository uses the request/app database connection).
    Returns 'done', 'failed', or None when there was nothing to do (the row was not 'queued',
    so another thread or an earlier click already has it). Never raises for an expected problem;
    `processing_status` ends as 'done' or 'failed', never stuck in 'processing'.
    The application's own `status` is never touched."""
    ref = f"application={application_id}"
    if not already_claimed and not applications_repo.claim_for_processing(application_id):
        log.info("Analysis skipped %s: not queued", ref)
        return None

    try:
        row = applications_repo.get_for_processing(application_id)
        resume = (row["resume_text"] or "") if row else ""
        if row is None or row["job_title"] is None:
            raise _NotReadyError("the job for this application no longer exists")
        if not resume.strip():
            raise _NotReadyError("no resume text is stored for this application")

        job = {key: row[key] for key in row.keys() if key.startswith("job_")}
        system, user, truncated, required = build_prompts(job, resume, settings.max_resume_chars)
        result = ai_client.ask_json(
            settings, system, user, validator=validate_analysis, log_ref=ref,
            mock_context={"resume": resume[:settings.max_resume_chars], "required_skills": required,
                          "min_experience": row["job_min_experience"]},
        )
        parsed, match = _rows_to_save(result.data)
        saved = applications_repo.save_analysis(application_id, parsed, match, result.provider)
    except Exception as exc:  # expected AI failures and unexpected bugs end the same way
        _log_failure(ref, exc)
        _mark_failed(application_id, ref)
        return "failed"

    if not saved:
        log.warning("Analysis result not saved %s: the application changed state meanwhile", ref)
        return None
    log.info("Analysis done %s provider=%s truncated=%s", ref, result.provider, truncated)
    return "done"


def _log_failure(ref, exc):
    """Class name always; the message only for our own exceptions, which are written to be safe
    (no resume text, no model reply, no key)."""
    if isinstance(exc, (ai_client.AIError, PromptError, _NotReadyError)):
        log.warning("Analysis failed %s reason=%s: %s", ref, type(exc).__name__, exc)
    else:
        log.error("Analysis failed %s reason=%s (unexpected)", ref, type(exc).__name__)


def _mark_failed(application_id, ref):
    try:
        applications_repo.mark_failed(application_id)
    except Exception as exc:
        log.error("Could not mark %s as failed: %s", ref, type(exc).__name__)


# --- reading a stored result for the page ----------------------------------------------------------

def _json_value(text):
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def stored_strings(text):
    value = _json_value(text)
    return [item for item in value if isinstance(item, str) and item.strip()] if isinstance(value, list) else []


def stored_objects(text, names):
    value = _json_value(text)
    if not isinstance(value, list):
        return []
    items = []
    for item in value:
        if isinstance(item, dict):
            items.append({name: "" if item.get(name) is None else str(item.get(name)) for name in names})
    return items


def result_view_from_row(row):
    """What a result page shows, parsed defensively (a corrupt stored value counts as empty,
    the page never crashes). None when there is no stored match result. `row` needs the columns
    full_name, contact, skills, education, experience, experience_years, projects, match_score,
    strengths, missing_skills, explanation, ai_provider. Used by the applicant page and by the
    recruiter's review pages (step 5)."""
    if row is None or row["match_score"] is None:
        return None
    try:
        score = max(0, min(100, int(row["match_score"])))
    except (TypeError, ValueError):
        return None
    years = row["experience_years"]
    try:
        years = float(years) if years is not None else None
    except (TypeError, ValueError):
        years = None
    return {
        "score": score,
        "explanation": row["explanation"] if isinstance(row["explanation"], str) else "",
        "strengths": stored_strings(row["strengths"]),
        "missing_skills": stored_strings(row["missing_skills"]),
        "full_name": row["full_name"] or "",
        "contact": row["contact"] or "",
        "skills": stored_strings(row["skills"]),
        "education": stored_objects(row["education"], ("degree", "institution", "years")),
        "experience": stored_objects(row["experience"], ("title", "company", "period", "summary")),
        "experience_years": years,
        "projects": stored_objects(row["projects"], ("name", "summary")),
        "provider": row["ai_provider"] or "",
        "is_mock": row["ai_provider"] == "mock",
    }


def load_result_view(application_id, applicant_id):
    """The applicant's own result (applicant-scoped: someone else's application gives None)."""
    return result_view_from_row(applications_repo.get_result_for_applicant(application_id, applicant_id))
