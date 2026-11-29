"""AI resume feedback for the applicant (step 6, feature B). No Flask imports.

Two ways to create the feedback, both ending in repo.save_feedback() (INSERT OR IGNORE, so a
second writer is ignored, never an error):
- automatically, in the background worker right after the score is saved (generate_after_scoring);
  its failure is logged and leaves no row, and can never change `processing_status` or the score;
- on the applicant's POST "Generate tips" (generate_for_applicant), inside the request, with the
  shorter interactive time budget. Does nothing when a row exists.

Stored in resume_feedback.feedback_text as JSON text:
    {"summary": "...", "tips": [{"title": "...", "detail": "..."}]}
and parsed defensively when shown: a corrupt row gives the "unavailable" state, never a crash.
Recruiters never see this feedback (no recruiter query reads the table)."""
import json
import logging

from app.repositories import interview_feedback as repo
from app.services import ai_client, ai_tasks
from app.services.ai_client import AIBadOutputError
from app.services.ai_tasks import Outcome, clean_line

log = logging.getLogger(__name__)

SYSTEM_PROMPT_FILE = "resume_feedback_system.txt"
USER_PROMPT_FILE = "resume_feedback_user.txt"
TASK = "resume_feedback"

SUMMARY_MIN, SUMMARY_MAX = 20, 400
TITLE_MIN, TITLE_MAX = 3, 80
DETAIL_MIN, DETAIL_MAX = 15, 400
TIPS_MIN, TIPS_MAX = 3, 6


# --- the validator ---------------------------------------------------------------------------------

def validate_feedback(data):
    """Strict check of the model's JSON. Returns a NEW dict {'summary': str, 'tips': [{'title',
    'detail'}]} or raises AIBadOutputError (a failed attempt: nothing is saved). 3 to 6 tips
    (fewer or more fails), every item is text, trimmed, within its length limits, free of markup
    and control characters; no repeated tip title or detail (case-insensitive). Unknown keys are
    dropped."""
    if not isinstance(data, dict):
        raise AIBadOutputError("the reply is not a JSON object")
    summary = clean_line(data.get("summary"), "summary", SUMMARY_MIN, SUMMARY_MAX)
    tips = data.get("tips")
    if not isinstance(tips, list):
        raise AIBadOutputError("tips must be a list")
    if not TIPS_MIN <= len(tips) <= TIPS_MAX:
        raise AIBadOutputError(f"tips must have {TIPS_MIN} to {TIPS_MAX} items")
    cleaned, titles, details = [], set(), set()
    for tip in tips:
        if not isinstance(tip, dict):
            raise AIBadOutputError("every tip must be an object")
        title = clean_line(tip.get("title"), "a tip title", TITLE_MIN, TITLE_MAX)
        detail = clean_line(tip.get("detail"), "a tip detail", DETAIL_MIN, DETAIL_MAX)
        if title.casefold() in titles or detail.casefold() in details:
            raise AIBadOutputError("the tips contain duplicates")
        titles.add(title.casefold())
        details.add(detail.casefold())
        cleaned.append({"title": title, "detail": detail})
    return {"summary": summary, "tips": cleaned}


# --- generating -------------------------------------------------------------------------------------

def _generate_and_save(settings, ctx, application_id, ref):
    """Ask the AI and store the result. Returns True when this call stored the row, False when a
    row already existed. Raises on any failure (the callers decide what that means)."""
    system, user, required, resume = ai_tasks.build_prompts(
        SYSTEM_PROMPT_FILE, USER_PROMPT_FILE, ctx, settings.max_resume_chars)
    result = ai_client.ask_json(
        settings, system, user, validator=validate_feedback, log_ref=ref,
        mock_context=ai_tasks.mock_context(TASK, ctx, required, resume),
    )
    text = json.dumps(result.data, ensure_ascii=False)
    stored = repo.save_feedback(application_id, text)
    if stored:
        log.info("Resume feedback saved %s provider=%s", ref, result.provider)
    return stored


def _log_failure(ref, exc):
    if isinstance(exc, (ai_client.AIError, ai_tasks.PromptError)):
        log.warning("Resume feedback failed %s reason=%s: %s", ref, type(exc).__name__, exc)
    else:
        log.error("Resume feedback failed %s reason=%s (unexpected)", ref, type(exc).__name__)


def generate_after_scoring(settings, application_id):
    """Background worker hook: called right after the score is saved. Needs an app context.
    NEVER raises and never touches `processing_status`, the score or `status`: any failure is
    logged (class name and safe message only) and leaves no row. Returns True when it stored
    the feedback."""
    ref = f"feedback application={application_id}"
    try:
        if repo.get_feedback(application_id) is not None:
            return False
        ctx = repo.context_for_worker(application_id)
        if ctx is None or ctx["processing_status"] != "done" or ctx["match_score"] is None:
            return False
        with ai_tasks.single_flight((TASK, application_id)) as acquired:
            if not acquired:
                return False
            return _generate_and_save(settings, ctx, application_id, ref)
    except Exception as exc:
        _log_failure(ref, exc)
        return False


_MESSAGES = {
    "created": ("Your tips are ready.", "success"),
    "exists": ("Your tips were already created, so nothing new was made.", "info"),
    "busy": ("Your tips are already being prepared. Reload this page in a moment.", "info"),
    "failed": ("We couldn't create your tips this time. Please try again in a moment.", "warning"),
    "not_ready": ("Tips are available once your resume has been analysed.", "info"),
}


def _outcome(status):
    message, category = _MESSAGES.get(status, ("", "info"))
    return Outcome(status, message, category)


def generate_for_applicant(config, application_id, applicant_id):
    """The "Generate tips" button. Needs an app context. Returns an Outcome with status
    'not_found' (missing or someone else's: the route answers 404), 'exists', 'not_ready',
    'busy', 'failed' or 'created'. A second click, or a click while the background worker
    is saving the same row, is harmless: the row is written once."""
    ref = f"feedback application={application_id}"
    ctx = repo.context_for_applicant(application_id, applicant_id)
    if ctx is None:
        return Outcome("not_found")
    if repo.get_feedback(application_id) is not None:
        return _outcome("exists")  # no AI call
    if ctx["processing_status"] != "done" or ctx["match_score"] is None:
        return _outcome("not_ready")

    with ai_tasks.single_flight((TASK, application_id)) as acquired:
        if not acquired:
            return _outcome("busy")
        try:
            settings = ai_tasks.interactive_settings(config)
            stored = _generate_and_save(settings, ctx, application_id, ref)
        except Exception as exc:
            _log_failure(ref, exc)
            return _outcome("failed")
    return _outcome("created" if stored else "exists")


# --- what the page shows ------------------------------------------------------------------------------

def parse_stored(text):
    """Stored JSON text -> {'summary', 'tips'} or None when it is missing or unusable. Defensive:
    wrong types, missing keys or invalid JSON give None, never an exception. Unusable tip items
    are skipped; no usable tip at all gives None."""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, dict) or not isinstance(value.get("tips"), list):
        return None
    tips = []
    for tip in value["tips"][:TIPS_MAX]:
        if (isinstance(tip, dict) and isinstance(tip.get("title"), str) and isinstance(tip.get("detail"), str)
                and tip["title"].strip() and tip["detail"].strip()):
            tips.append({"title": tip["title"].strip(), "detail": tip["detail"].strip()})
    if not tips:
        return None
    summary = value.get("summary")
    return {"summary": summary.strip() if isinstance(summary, str) else "", "tips": tips}


def card_view(application_id):
    """Data for the applicant's tips card. `state` is:
    'ready'       tips exist and parse: show them
    'unavailable' a row exists but cannot be read: show "not available" (no button: a row exists)
    'generating'  no row yet, and this server is writing it right now
    'missing'     no row: show "Tips are not ready" and the Generate tips button"""
    row = repo.get_feedback(application_id)
    if row is not None:
        parsed = parse_stored(row["feedback_text"])
        if parsed is None:
            return {"state": "unavailable", "summary": "", "tips": []}
        return {"state": "ready", **parsed}
    if ai_tasks.is_in_flight((TASK, application_id)):
        return {"state": "generating", "summary": "", "tips": []}
    return {"state": "missing", "summary": "", "tips": []}
