"""AI interview questions for the recruiter (step 6, feature A). No Flask imports.

Rules this module keeps:
- generation only runs from a POST (the route), never from a page view;
- only for an application that is `shortlisted` AND analysed (`processing_status = 'done'`);
- if questions exist, nothing is generated and no AI call is made;
- 5 technical + 3 behavioral questions are saved in one transaction (the repository checks
  "none yet" inside that same transaction, so two simultaneous requests store 8 rows, not 16);
- a failure saves nothing and shows a friendly message (no provider error text);
- the AI never changes applications.status or a score.
"""
import logging

from app.repositories import interview_feedback as repo
from app.services import ai_client, ai_tasks
from app.services.ai_client import AIBadOutputError
from app.services.ai_tasks import Outcome, clean_line

log = logging.getLogger(__name__)

SYSTEM_PROMPT_FILE = "interview_questions_system.txt"
USER_PROMPT_FILE = "interview_questions_user.txt"
TASK = "interview_questions"

TECHNICAL_COUNT = 5
BEHAVIORAL_COUNT = 3
QUESTION_MIN, QUESTION_MAX = 15, 400


# --- the validator ---------------------------------------------------------------------------------

def _question_list(data, key, count):
    value = data.get(key)
    if not isinstance(value, list):
        raise AIBadOutputError(f"{key} must be a list")
    if len(value) != count:
        raise AIBadOutputError(f"{key} must have exactly {count} questions")
    return [clean_line(item, f"a {key} question", QUESTION_MIN, QUESTION_MAX) for item in value]


def validate_questions(data):
    """Strict check of the model's JSON. Returns a NEW dict {'technical': [5 str], 'behavioral':
    [3 str]} or raises AIBadOutputError (a failed attempt: nothing is saved). Counts must be
    exact (too few and too many both fail), every item is text, trimmed, 15-400 characters,
    free of markup and control characters, and no question repeats (case-insensitive, across
    both lists). Unknown keys are dropped."""
    if not isinstance(data, dict):
        raise AIBadOutputError("the reply is not a JSON object")
    technical = _question_list(data, "technical", TECHNICAL_COUNT)
    behavioral = _question_list(data, "behavioral", BEHAVIORAL_COUNT)
    keys = {text.casefold() for text in technical + behavioral}
    if len(keys) != TECHNICAL_COUNT + BEHAVIORAL_COUNT:
        raise AIBadOutputError("the questions contain duplicates")
    return {"technical": technical, "behavioral": behavioral}


# --- generating -------------------------------------------------------------------------------------

_MESSAGES = {
    "created": ("Interview questions are ready.", "success"),
    "exists": ("Interview questions were already generated, so nothing new was created.", "info"),
    "busy": ("Interview questions are already being generated for this applicant. "
             "Reload this page in a moment.", "info"),
    "failed": ("We couldn't generate the questions this time. Nothing was saved. "
               "Please try again in a moment.", "warning"),
    "not_shortlisted": ("Interview questions can only be generated for shortlisted applicants. "
                        "Shortlist this applicant first.", "warning"),
    "not_analysed": ("Interview questions need a finished resume analysis, and this application "
                     "doesn't have one yet.", "warning"),
}


def _outcome(status):
    message, category = _MESSAGES.get(status, ("", "info"))
    return Outcome(status, message, category)


def generate(config, application_id, recruiter_id):
    """Generate and save the questions for one of the recruiter's applications.

    Needs an app context (the repository uses the request's connection). Returns an Outcome whose
    status is one of: 'not_found' (missing or someone else's: the route answers 404), 'exists',
    'not_shortlisted', 'not_analysed', 'busy', 'failed', 'created'. Never raises for an
    expected problem. `config` is the app config (a mapping)."""
    ref = f"interview application={application_id}"
    ctx = repo.context_for_recruiter(application_id, recruiter_id)
    if ctx is None:
        return Outcome("not_found")
    if repo.count_questions(application_id):
        return _outcome("exists")  # no AI call, no new rows
    if ctx["processing_status"] != "done" or ctx["match_score"] is None:
        return _outcome("not_analysed")
    if ctx["status"] != "shortlisted":
        return _outcome("not_shortlisted")

    with ai_tasks.single_flight((TASK, application_id)) as acquired:
        if not acquired:
            return _outcome("busy")
        try:
            settings = ai_tasks.interactive_settings(config)
            system, user, required, resume = ai_tasks.build_prompts(
                SYSTEM_PROMPT_FILE, USER_PROMPT_FILE, ctx, settings.max_resume_chars)
            result = ai_client.ask_json(
                settings, system, user, validator=validate_questions, log_ref=ref,
                mock_context=ai_tasks.mock_context(TASK, ctx, required, resume),
            )
            saved = repo.save_questions(
                application_id, recruiter_id, result.data["technical"], result.data["behavioral"])
        except Exception as exc:  # expected AI failures and unexpected bugs end the same way
            _log_failure(ref, exc)
            return _outcome("failed")

    if saved == "missing":
        return Outcome("not_found")
    if saved == "not_allowed":  # the recruiter moved the applicant while the AI was working
        return _outcome("not_shortlisted")
    if saved == "exists":       # another request saved first: show theirs
        return _outcome("exists")
    log.info("Interview questions saved %s provider=%s", ref, result.provider)
    return _outcome("created")


def _log_failure(ref, exc):
    """Class name always; the message only for our own exceptions (written to be safe: no resume
    text, no model reply, no key)."""
    if isinstance(exc, (ai_client.AIError, ai_tasks.PromptError)):
        log.warning("Interview questions failed %s reason=%s: %s", ref, type(exc).__name__, exc)
    else:
        log.error("Interview questions failed %s reason=%s (unexpected)", ref, type(exc).__name__)


# --- what the page shows ------------------------------------------------------------------------------

def card_view(application_id, status, processing_status):
    """Data for the recruiter's interview-questions card. Questions that exist are always shown,
    whatever the application's status is now. `can_generate` is true only when there are none yet
    and the application is shortlisted and analysed."""
    rows = repo.list_questions(application_id)
    technical = [r["question_text"] for r in rows if r["question_type"] == "technical"]
    behavioral = [r["question_text"] for r in rows if r["question_type"] == "behavioral"]
    has_questions = bool(technical or behavioral)
    return {
        "has_questions": has_questions,
        "technical": technical,
        "behavioral": behavioral,
        "created_at": rows[0]["created_at"] if rows else None,
        "can_generate": (not has_questions) and status == "shortlisted" and processing_status == "done",
        "technical_count": TECHNICAL_COUNT,
        "behavioral_count": BEHAVIORAL_COUNT,
    }
