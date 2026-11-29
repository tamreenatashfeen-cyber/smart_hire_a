from flask import Blueprint

from app import security

bp = Blueprint("applicant", __name__, url_prefix="/applicant")
# Every route in this blueprint, now and later, is applicant-only (NFR-03).
bp.before_request(security.require_role("Applicant"))

from app.blueprints.applicant import routes  # noqa: E402,F401
