"""The daily summary job (step 7). One APScheduler 3.x BackgroundScheduler, one cron job a day.

It starts at most once per process, and never:
- in tests (TESTING) or when SCHEDULER_ENABLED is off;
- in the parent process of the Flask debug reloader (only the child, WERKZEUG_RUN_MAIN=true, starts it).
The job only fires while the app is running. A run missed while the app was off is NOT replayed
after the grace period (misfire_grace_time); use `flask --app run send-daily-summary` for that.
Run one server process only: several (e.g. gunicorn workers) would each start a scheduler.
"""
import atexit
import logging
import os
import threading
from zoneinfo import ZoneInfo

try:  # the app must still start if the package is missing
    from apscheduler.schedulers.background import BackgroundScheduler
except ImportError:
    BackgroundScheduler = None

from app.services import email_service

log = logging.getLogger(__name__)

JOB_ID = "daily_summary"
MISFIRE_GRACE_SECONDS = 3600
DEFAULT_TIMEZONE = "Asia/Karachi"

_lock = threading.Lock()
_scheduler = None


def _hour(app):
    try:
        return min(23, max(0, int(app.config.get("DAILY_SUMMARY_HOUR", 8))))
    except (TypeError, ValueError):
        return 8


def _timezone_name(app):
    name = str(app.config.get("SCHEDULER_TIMEZONE") or DEFAULT_TIMEZONE).strip()
    try:
        ZoneInfo(name)
    except Exception:  # unknown name, or no tz database on this machine
        log.warning("SCHEDULER_TIMEZONE '%s' is not available, using UTC", name[:60])
        return "UTC"
    return name


def run_daily_summary(app):
    """What the cron job runs. Never raises."""
    try:
        if not app.config.get("EMAIL_AUTO_SEND", True):
            log.info("Daily summary skipped: EMAIL_AUTO_SEND is off")
            return
        with app.app_context():
            result = email_service.send_daily_summaries(since_hours=24)
        log.info("Daily summary done: %s recruiter(s), %s sent, %s failed",
                 result.recruiters, result.sent, result.failed)
    except Exception as exc:
        log.error("Daily summary job failed reason=%s", type(exc).__name__)


def start_scheduler(app):
    """Returns True when a scheduler was started by this call."""
    global _scheduler
    if app.config.get("TESTING") or not app.config.get("SCHEDULER_ENABLED", True):
        return False
    if app.debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return False  # the reloader's parent process
    if BackgroundScheduler is None:
        log.warning("APScheduler is not installed: the daily summary will not run on its own")
        return False
    with _lock:
        if _scheduler is not None:
            return False
        try:
            scheduler = BackgroundScheduler(timezone=_timezone_name(app))
            scheduler.add_job(
                run_daily_summary, "cron", args=[app], hour=_hour(app), minute=0, id=JOB_ID,
                coalesce=True, max_instances=1, misfire_grace_time=MISFIRE_GRACE_SECONDS,
                replace_existing=True,
            )
            scheduler.start()
        except Exception as exc:
            log.error("Could not start the scheduler reason=%s", type(exc).__name__)
            return False
        _scheduler = scheduler
        atexit.register(shutdown_scheduler)
    log.info("Daily summary scheduled for %02d:00 (%s)", _hour(app), _timezone_name(app))
    return True


def shutdown_scheduler():
    global _scheduler
    with _lock:
        scheduler, _scheduler = _scheduler, None
    if scheduler is not None:
        try:
            scheduler.shutdown(wait=False)
        except Exception as exc:
            log.warning("Scheduler shutdown problem reason=%s", type(exc).__name__)
