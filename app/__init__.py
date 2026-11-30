"""SmartHire application factory."""
import os
from pathlib import Path

from flask import Flask, render_template

from config import INSTANCE_DIR, config_by_name


def create_app(config_name=None, test_config=None):
    config_name = config_name or os.environ.get("APP_ENV", "development")
    if config_name not in config_by_name:
        raise RuntimeError(f"Unknown APP_ENV '{config_name}'.")
    if config_name == "production" and not os.environ.get("SECRET_KEY"):
        raise RuntimeError("SECRET_KEY must be set when APP_ENV=production.")

    app = Flask(__name__, instance_path=str(INSTANCE_DIR))
    app.config.from_object(config_by_name[config_name])
    if test_config:
        app.config.update(test_config)

    @app.after_request
    def add_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Referrer-Policy", "strict-origin-when-cross-origin"
        )
        response.headers.setdefault(
            "Permissions-Policy",
            "geolocation=(), microphone=(), camera=(), payment=(), usb=()",
        )
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self' https://cdn.jsdelivr.net; "
            "style-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; "
            "font-src 'self' https://cdn.jsdelivr.net data:; "
            "img-src 'self' data:; "
            "connect-src 'self'",
        )
        if app.config.get("SESSION_COOKIE_SECURE"):
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response

    Path(app.config["UPLOAD_FOLDER"]).mkdir(parents=True, exist_ok=True)

    from app import cli, db, security
    from app.utils import filters

    db.init_app(app)
    security.init_app(app)
    cli.init_app(app)
    filters.init_app(app)

    from app.blueprints.applicant import bp as applicant_bp
    from app.blueprints.auth import bp as auth_bp
    from app.blueprints.main import bp as main_bp
    from app.blueprints.recruiter import bp as recruiter_bp
    from app.blueprints.resumes import bp as resumes_bp

    for blueprint in (main_bp, auth_bp, recruiter_bp, applicant_bp, resumes_bp):
        app.register_blueprint(blueprint)

    _register_error_handlers(app)

    with app.app_context():
        db.init_db()
        # A restart can leave an analysis half-done: mark it failed so "Try again" appears.
        from app.services import processing_service
        processing_service.recover_interrupted()

    from app import scheduler  # step 7: daily summary job (starts once, never in tests)
    scheduler.start_scheduler(app)

    return app


def _register_error_handlers(app):
    messages = {
        400: ("Request not accepted", None),
        403: ("Access denied", "Your account does not have access to this page."),
        404: ("Page not found", "Check the address, or go back to your home page."),
        413: ("File too large", "That file is larger than {mb} MB, so it was not uploaded. "
                                "Choose a smaller file (saving it as a PDF often makes it smaller) and try again."),
        500: ("Something went wrong", "The error has been logged. Try again in a moment."),
    }

    def handler(error):
        code = getattr(error, "code", 500) or 500
        title, text = messages.get(code, messages[500])
        if code == 400:
            text = getattr(error, "description", None) or "The request could not be processed."
        if text and "{mb}" in text:
            text = text.format(mb=app.config["MAX_UPLOAD_MB"])
        return render_template("errors/error.html", code=code, title=title, message=text), code

    for code in messages:
        app.register_error_handler(code, handler)
