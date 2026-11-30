"""Application configuration.

Values come from environment variables (or a local .env file, which is
excluded from Git because the repository will be public).
"""
import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"

load_dotenv(BASE_DIR / ".env")


def _env_number(name, default, cast=int, minimum=0):
    """Read a number from the environment. A missing, empty, invalid or too
    small value gives the default, so a typo in .env cannot stop the app."""
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = cast(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def _env_bool(name, default):
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _env_text(name, default=""):
    return (os.environ.get(name) or default).strip()


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY") or "dev-only-change-me"

    DATABASE = os.environ.get("DATABASE_PATH") or str(INSTANCE_DIR / "smarthire.db")
    UPLOAD_FOLDER = os.environ.get("UPLOAD_FOLDER") or str(
        INSTANCE_DIR / "uploads" / "resumes"
    )

    # Resume size limit (NFR-04). The request limit is 1 MB higher so that
    # multipart overhead never rejects a file that is exactly at the limit;
    # the exact check happens in the upload validator.
    MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "5"))
    MAX_CONTENT_LENGTH = (MAX_UPLOAD_MB + 1) * 1024 * 1024

    # Sessions end after this many minutes without activity (NFR-02).
    SESSION_IDLE_MINUTES = int(os.environ.get("SESSION_IDLE_MINUTES", "30"))
    PERMANENT_SESSION_LIFETIME = timedelta(minutes=SESSION_IDLE_MINUTES)
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = False

    CSRF_ENABLED = True

    # --- AI screening (step 4) -------------------------------------------
    # auto = Gemini first, then Groq (a provider without a key is skipped)
    # gemini | groq = that provider only
    # mock = offline demo analysis, mock_fail = always fails (to demo the failed state)
    AI_PROVIDER = _env_text("AI_PROVIDER", "auto").lower()
    GEMINI_API_KEY = _env_text("GEMINI_API_KEY")
    GROQ_API_KEY = _env_text("GROQ_API_KEY")
    # Empty means "use the default model named in app/services/ai_client.py".
    GEMINI_MODEL = _env_text("GEMINI_MODEL")
    GROQ_MODEL = _env_text("GROQ_MODEL")

    AI_TIMEOUT_SECONDS = _env_number("AI_TIMEOUT_SECONDS", 20, float, 1)
    AI_MAX_ATTEMPTS = _env_number("AI_MAX_ATTEMPTS", 3, int, 1)
    AI_RETRY_BASE_SECONDS = _env_number("AI_RETRY_BASE_SECONDS", 1, float, 0)
    AI_TOTAL_BUDGET_SECONDS = _env_number("AI_TOTAL_BUDGET_SECONDS", 90, float, 1)
    AI_MAX_RESUME_CHARS = _env_number("AI_MAX_RESUME_CHARS", 12000, int, 500)
    AI_MAX_WORKERS = _env_number("AI_MAX_WORKERS", 2, int, 1)
    AI_QUEUE_STALE_MINUTES = _env_number("AI_QUEUE_STALE_MINUTES", 5, float, 0)

    # --- AI interview questions and resume feedback (step 6) ---------------
    # Total time budget for AI work that runs INSIDE a web request (generating interview
    # questions, the applicant's "Generate tips" button). Shorter than AI_TOTAL_BUDGET_SECONDS,
    # which the background analysis uses, because a person is waiting.
    AI_INTERACTIVE_BUDGET_SECONDS = _env_number("AI_INTERACTIVE_BUDGET_SECONDS", 40, float, 1)
    # Create the applicant's resume feedback in the background right after the score is saved.
    AI_FEEDBACK_AUTO = _env_bool("AI_FEEDBACK_AUTO", True)

    # AI_AUTO_START: start the analysis in a background thread after applying.
    # AI_RUN_SYNC: run it inside the request instead (used by tests).
    AI_AUTO_START = _env_bool("AI_AUTO_START", True)
    AI_RUN_SYNC = _env_bool("AI_RUN_SYNC", False)

    # --- Email notifications and the daily summary (step 7) -------------------
    EMAIL_BACKEND = _env_text("EMAIL_BACKEND", "file").lower()   # file | smtp
    MAIL_OUTBOX_FOLDER = _env_text("MAIL_OUTBOX_FOLDER") or str(INSTANCE_DIR / "outbox")
    MAIL_SERVER = _env_text("MAIL_SERVER", "smtp.gmail.com")
    MAIL_PORT = _env_number("MAIL_PORT", 587, int, 1)
    MAIL_USE_TLS = _env_bool("MAIL_USE_TLS", True)
    MAIL_USERNAME = _env_text("MAIL_USERNAME")
    MAIL_APP_PASSWORD = _env_text("MAIL_APP_PASSWORD")
    MAIL_FROM_NAME = _env_text("MAIL_FROM_NAME", "SmartHire")
    MAIL_TIMEOUT_SECONDS = _env_number("MAIL_TIMEOUT_SECONDS", 15, float, 1)
    EMAIL_AUTO_SEND = _env_bool("EMAIL_AUTO_SEND", True)
    EMAIL_RUN_SYNC = _env_bool("EMAIL_RUN_SYNC", False)
    SCHEDULER_ENABLED = _env_bool("SCHEDULER_ENABLED", True)
    DAILY_SUMMARY_HOUR = _env_number("DAILY_SUMMARY_HOUR", 8, int, 0)
    SCHEDULER_TIMEZONE = _env_text("SCHEDULER_TIMEZONE", "Asia/Karachi")


class DevelopmentConfig(Config):
    DEBUG = True


class ProductionConfig(Config):
    DEBUG = False
    SESSION_COOKIE_SECURE = True


class TestingConfig(Config):
    TESTING = True
    SECRET_KEY = "test-secret-key"
    # Tests never start background work and never see real keys from .env.
    AI_AUTO_START = False
    AI_RUN_SYNC = False
    # Off in tests so the step 4 tests see exactly the AI calls they expect; the step 6 tests
    # switch it on where they need it.
    AI_FEEDBACK_AUTO = False
    AI_PROVIDER = "mock"
    GEMINI_API_KEY = ""
    GROQ_API_KEY = ""
    # Step 7: tests send nothing, never use .env mail settings, never start the scheduler.
    EMAIL_BACKEND = "file"
    MAIL_USERNAME = ""
    MAIL_APP_PASSWORD = ""
    EMAIL_AUTO_SEND = False
    EMAIL_RUN_SYNC = False
    SCHEDULER_ENABLED = False


config_by_name = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
}
