"""Pieces shared by the two step 6 AI tasks (interview questions, resume feedback).
No Flask imports: the settings arrive as a plain mapping.

What lives here, so the two services do not repeat it:
- Outcome: what a service tells the route (a status the route maps to 404 / a flash message);
- single_flight(): stops the same task from running twice at once inside this process;
- interactive_settings(): the AI settings with the shorter budget used inside a request;
- build_prompts(): fills a prompt pair with the same untrusted-text rules as step 4;
- clean_line(): the strict checks every AI text must pass before it is saved.

Reused from step 4 (not copied): screening_service.load_prompt / neutralise_delimiters /
PromptError / stored_strings, ai_client delimiters, AISettings and AIBadOutputError.
"""
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass, replace
from string import Template

from app.services import ai_client, screening_service
from app.services.ai_client import AIBadOutputError
from app.services.screening_service import PromptError
from app.utils.skills import split_skills

ANALYSIS_START = "<<<ANALYSIS_START>>>"
ANALYSIS_END = "<<<ANALYSIS_END>>>"

DEFAULT_INTERACTIVE_BUDGET = 40.0


@dataclass(frozen=True)
class Outcome:
    """What a service returns to a route. `status` is a short code the route can branch on,
    `message` is safe to flash (never a provider error), `category` is the flash category."""
    status: str
    message: str = ""
    category: str = "info"


# --- the same task must not run twice at once -----------------------------------------------

_in_flight = set()
_in_flight_lock = threading.Lock()


@contextmanager
def single_flight(key):
    """`with single_flight(("feedback", 7)) as acquired:` acquired is False when the same key is
    already running in this process. This only saves a second AI call; the database decides
    correctness (see the repository), because a second server process would not see this set."""
    with _in_flight_lock:
        acquired = key not in _in_flight
        if acquired:
            _in_flight.add(key)
    try:
        yield acquired
    finally:
        if acquired:
            with _in_flight_lock:
                _in_flight.discard(key)


def is_in_flight(key):
    with _in_flight_lock:
        return key in _in_flight


# --- settings -----------------------------------------------------------------------------------

def interactive_settings(config):
    """AISettings from the app config, with AI_INTERACTIVE_BUDGET_SECONDS as the total budget,
    for work that runs inside a web request (a person is waiting)."""
    settings = ai_client.AISettings.from_config(config)
    try:
        budget = float(config.get("AI_INTERACTIVE_BUDGET_SECONDS") or DEFAULT_INTERACTIVE_BUDGET)
    except (TypeError, ValueError):
        budget = DEFAULT_INTERACTIVE_BUDGET
    if not budget > 0:  # also catches NaN
        budget = DEFAULT_INTERACTIVE_BUDGET
    return replace(settings, total_budget_seconds=budget)


# --- prompts ------------------------------------------------------------------------------------

_ANALYSIS_DELIMITER = re.compile(r"<<<\s*ANALYSIS_(?:START|END)\s*>>>", re.IGNORECASE)


def neutralise(text):
    """Remove every JOB / RESUME / ANALYSIS start or end marker (any case or spacing), repeating
    until none is left (removing one marker can join two pieces into a new one)."""
    text = text or ""
    while True:
        cleaned = _ANALYSIS_DELIMITER.sub("", screening_service.neutralise_delimiters(text))
        if cleaned == text:
            return cleaned
        text = cleaned


def _bullets(items):
    return "\n".join("- " + neutralise(item) for item in items) or "(none)"


def _names(items):
    return ", ".join(neutralise(item) for item in items) or "(none)"


def build_prompts(system_file, user_file, ctx, max_chars):
    """(system_prompt, user_prompt, required_skills, resume_used).

    `ctx` is a row/dict from the repository (job_title, job_description, job_required_skills,
    job_min_experience, resume_text, parsed_skills, strengths, missing_skills, match_score).
    The system prompt only receives the delimiter names: nothing from the resume or the job
    can reach it. Placeholders are filled with string.Template (never str.format) and a value
    is inserted as it is. The resume is cut to `max_chars`."""
    required = split_skills(neutralise(ctx["job_required_skills"] or ""))
    resume = neutralise(ctx["resume_text"] or "")
    if len(resume) > max_chars:
        resume = resume[:max_chars].rstrip() + screening_service._CUT_MARKER
    try:
        score = int(ctx["match_score"])
    except (TypeError, ValueError):
        score = 0
    try:
        minimum = f"{float(ctx['job_min_experience'] or 0):g}"
    except (TypeError, ValueError):
        minimum = "0"

    values = {
        "job_start": ai_client.JOB_START, "job_end": ai_client.JOB_END,
        "resume_start": ai_client.RESUME_START, "resume_end": ai_client.RESUME_END,
        "analysis_start": ANALYSIS_START, "analysis_end": ANALYSIS_END,
        "job_title": neutralise(ctx["job_title"] or ""),
        "job_description": neutralise(ctx["job_description"] or ""),
        "min_experience": minimum,
        "required_skills": ", ".join(required) or "(none listed)",
        "resume_text": resume,
        "match_score": str(score),
        "parsed_skills": _names(screening_service.stored_strings(ctx["parsed_skills"])),
        "strengths": _bullets(screening_service.stored_strings(ctx["strengths"])),
        "missing_skills": _names(screening_service.stored_strings(ctx["missing_skills"])),
    }
    try:
        system = Template(screening_service.load_prompt(system_file)).substitute(values)
        user = Template(screening_service.load_prompt(user_file)).substitute(values)
    except (KeyError, ValueError):
        raise PromptError("A prompt file has a placeholder this program does not know") from None
    return system, user, required, resume


def mock_context(task, ctx, required, resume):
    """What the offline mock needs (ai_mocks reads it). Plain lists and text, no row objects."""
    return {
        "task": task,
        "job_title": ctx["job_title"] or "",
        "required_skills": required,
        "min_experience": ctx["job_min_experience"],
        "resume": resume,
        "skills": screening_service.stored_strings(ctx["parsed_skills"]),
        "strengths": screening_service.stored_strings(ctx["strengths"]),
        "missing_skills": screening_service.stored_strings(ctx["missing_skills"]),
    }


# --- strict checks for AI text --------------------------------------------------------------------

# An HTML tag or comment, or an HTML entity. Pages escape everything anyway; this keeps markup
# out of the database, and a reply that contains it counts as a failed attempt.
_MARKUP = re.compile(r"<\s*[/A-Za-z!?]|&(?:#\d{1,7}|#[xX][0-9A-Fa-f]{1,6}|[A-Za-z][A-Za-z0-9]{1,15});")

# Defence in depth for the fairness rule (the prompts are the main defence). Whole words or
# phrases only, so "manage" or "storage" can never match. Deliberately short and conservative.
_PERSONAL_TRAIT = re.compile(
    r"\b(?:gender|religion|religious|nationality|ethnicity|ethnic|marital|married|pregnant|"
    r"pregnancy|date of birth|how old|years old|your age|family status|have children|"
    r"disability|disabled|medical condition|health condition|photograph|your photo|"
    r"profile photo|profile picture)\b",
    re.IGNORECASE,
)


def clean_line(value, label, min_len, max_len):
    """One piece of AI text: must be text, control and invisible characters become spaces,
    whitespace is collapsed. Raises AIBadOutputError (a failed attempt, never saved) when it is
    too short, too long, contains markup, or touches a protected personal trait. The message
    names the field, never the text."""
    if not isinstance(value, str):
        raise AIBadOutputError(f"{label} must be text")
    text = screening_service._clean_text(value, 10_000)
    if len(text) < min_len:
        raise AIBadOutputError(f"{label} is empty or too short")
    if len(text) > max_len:
        raise AIBadOutputError(f"{label} is too long")
    if _MARKUP.search(text):
        raise AIBadOutputError(f"{label} contains markup")
    if _PERSONAL_TRAIT.search(text):
        raise AIBadOutputError(f"{label} refers to a personal trait")
    return text
