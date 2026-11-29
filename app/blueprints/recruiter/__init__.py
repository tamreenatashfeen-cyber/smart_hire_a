from flask import Blueprint

from app import security

bp = Blueprint("recruiter", __name__, url_prefix="/recruiter")
# Every route in this blueprint, now and later, is recruiter-only (NFR-03).
bp.before_request(security.require_role("Recruiter"))

from app.blueprints.recruiter import routes  # noqa: E402,F401
