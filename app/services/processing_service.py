"""Running the AI analysis in the background, "Try again", and the state the pages show.

No request objects in here: the route passes the real Flask app object (never the
`current_app` proxy, which does not work in another thread) and plain ids.

How a run goes:
1. start() claims the row (queued -> processing, one conditional UPDATE), so a double click or
   two threads can never analyse the same application twice.
2. The work runs in a daemon thread (a long AI call must not block Ctrl+C or shutdown), at most
   AI_MAX_WORKERS at a time. The thread has its own app context, so its own database
   connection, which is closed when it ends.
3. Whatever happens in the thread, the row ends as 'done' or 'failed', never stuck in 'processing'.

Limitation: the threads live inside the web server process. If the server stops mid-analysis,
the row is left in 'processing'; recover_interrupted() turns such rows into 'failed' at the next
start. That is correct for one server process (this project). With several server processes, one
starting up would also fail the others' running analyses, so it would need a heartbeat column.
(A run whose row was flipped to 'failed' this way can still save its result: save_analysis()
accepts a 'failed' row.)
"""
import enum
import logging
import threading
from datetime import datetime, timedelta, timezone

from app.repositories import applications as applications_repo
from app.services import ai_client, feedback_service, screening_service

log = logging.getLogger(__name__)

REFRESH_SECONDS = 3            # how often an "in progress" page reloads itself
WORKING_PAGE_MINUTES = 10      # an application older than this is not auto-refreshed while 'processing'
_DB_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


class ReprocessOutcome(enum.Enum):
    STARTED = "started"
    NOT_ALLOWED = "not_allowed"
    NOT_FOUND = "not_found"


# --- limiting the number of analyses at once ----------------------------------------------------

_slots_lock = threading.Lock()


def _slots(app):
    """The semaphore that limits parallel analyses for this app (made on first use, so it
    follows AI_MAX_WORKERS)."""
    with _slots_lock:
        semaphore = app.extensions.get("smarthire_ai_slots")
        if semaphore is None:
            semaphore = threading.Semaphore(max(1, int(app.config.get("AI_MAX_WORKERS", 2))))
            app.extensions["smarthire_ai_slots"] = semaphore
        return semaphore


# --- the work -------------------------------------------------------------------------------------

def _work(app, settings, application_id):
    """Runs in the background thread (or inline in sync mode). The application row is already
    claimed. Catches everything: a crash ends as 'failed', never as a stuck 'processing'.
    Step 6: when the analysis ended as 'done', the applicant's resume feedback is made next
    (see _prepare_feedback); it can never change that result."""
    with _slots(app):
        try:
            with app.app_context():
                outcome = None
                try:
                    outcome = screening_service.process_application(
                        settings, application_id, already_claimed=True)
                except BaseException as exc:
                    # Class name only: a message could hold text from the resume or the reply.
                    log.error("Analysis worker crashed application=%s reason=%s",
                              application_id, type(exc).__name__)
                    try:
                        applications_repo.mark_failed(application_id)
                    except Exception as db_exc:
                        log.error("Could not mark application=%s as failed: %s",
                                  application_id, type(db_exc).__name__)
                    if isinstance(exc, KeyboardInterrupt):
                        raise
                if outcome == "done" and app.config.get("AI_FEEDBACK_AUTO", True):
                    _prepare_feedback(settings, application_id)
        except Exception as exc:  # the app context itself failed to set up or tear down
            log.error("Analysis worker problem application=%s reason=%s", application_id, type(exc).__name__)


def _prepare_feedback(settings, application_id):
    """Step 6: make the applicant's resume feedback right after the score was saved. The score and
    `processing_status = 'done'` are already committed, so nothing here can undo them:
    generate_after_scoring() never raises (a failure is logged and leaves no row), and the
    applicant can press "Generate tips" later."""
    try:
        feedback_service.generate_after_scoring(settings, application_id)
    except Exception as exc:  # belt and braces: it should never get here
        log.error("Feedback hook crashed application=%s reason=%s", application_id, type(exc).__name__)


def start(app, application_id):
    """Claim the application and analyse it (in a thread, or inline when AI_RUN_SYNC is on).

    Returns True when an analysis was started, False when nothing was (auto start is off,
    someone else already claimed the row, or something went wrong). Never raises: the
    application is already saved, and a failure here must not turn into an error page."""
    if not app.config.get("AI_AUTO_START", True):
        return False
    try:
        with app.app_context():
            if not applications_repo.claim_for_processing(application_id):
                return False
    except Exception as exc:
        log.error("Could not start analysis application=%s reason=%s", application_id, type(exc).__name__)
        return False

    settings = ai_client.AISettings.from_config(app.config)
    if app.config.get("AI_RUN_SYNC", False):
        _work(app, settings, application_id)
        return True
    try:
        thread = threading.Thread(target=_work, args=(app, settings, application_id),
                                  name=f"analysis-{application_id}", daemon=True)
        thread.start()
    except Exception as exc:  # for example "can't start new thread"
        log.error("Could not start analysis thread application=%s reason=%s",
                  application_id, type(exc).__name__)
        _fail_quietly(app, application_id)
        return False
    return True


def _fail_quietly(app, application_id):
    try:
        with app.app_context():
            applications_repo.mark_failed(application_id)
    except Exception as exc:
        log.error("Could not mark application=%s as failed: %s", application_id, type(exc).__name__)


# --- startup recovery and "Try again" ------------------------------------------------------------

def recover_interrupted():
    """Rows left in 'processing' by a stopped server become 'failed'. Call inside an app
    context (create_app does, after init_db). Returns the number of rows changed."""
    count = applications_repo.recover_interrupted()
    if count:
        log.warning("Marked %s interrupted analysis(es) as failed at startup", count)
    return count


def request_reprocess(app, application_id, applicant_id):
    """"Try again". Allowed for the owner when the analysis failed, or when the application has
    been waiting in 'queued' for longer than AI_QUEUE_STALE_MINUTES (rows from step 3, rows lost
    in a restart). Returns a ReprocessOutcome; a missing application and someone else's give the
    same NOT_FOUND."""
    with app.app_context():
        row = applications_repo.get_processing_state(application_id, applicant_id)
        if row is None:
            return ReprocessOutcome.NOT_FOUND
        if not app.config.get("AI_AUTO_START", True):
            return ReprocessOutcome.NOT_ALLOWED  # nothing would run, so do not change the row
        state = analysis_state(row["processing_status"], row["applied_at"],
                               app.config.get("AI_QUEUE_STALE_MINUTES", 5))
        if state not in ("failed", "stalled"):
            return ReprocessOutcome.NOT_ALLOWED
        if row["processing_status"] == "failed" and not applications_repo.requeue_failed(application_id):
            return ReprocessOutcome.NOT_ALLOWED  # another click got there first

    return ReprocessOutcome.STARTED if start(app, application_id) else ReprocessOutcome.NOT_ALLOWED


# --- what the pages show -------------------------------------------------------------------------------

def _parse_db_time(value):
    try:
        return datetime.strptime(str(value)[:19], _DB_TIME_FORMAT).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def analysis_state(processing_status, applied_at, stale_minutes, now=None):
    """The state a page shows:
    'done'     the result can be shown
    'failed'   the analysis failed (show "Try again")
    'working'  queued or processing, recent: the page refreshes itself
    'stalled'  queued for longer than `stale_minutes` (or an unreadable date): show "Try again"
    'slow'     processing for a long time: say so, no endless refresh
    Times in the database are UTC."""
    if processing_status == "done":
        return "done"
    if processing_status == "failed":
        return "failed"
    now = now or datetime.now(timezone.utc)
    started = _parse_db_time(applied_at)
    age = (now - started) if started else None
    if processing_status == "queued":
        if age is None or age >= timedelta(minutes=float(stale_minutes)):
            return "stalled"
        return "working"
    if processing_status == "processing":
        if age is None or age >= timedelta(minutes=WORKING_PAGE_MINUTES):
            return "slow"
        return "working"
    return "stalled"
